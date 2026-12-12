// Offline support. Bump VERSION when you change app files so phones pick up the update.
const VERSION = "dm-shell-v22";
const TILES = "dm-tiles"; // map tiles seen online: newest TILE_LIMIT kept
const TILE_LIMIT = 1500; // ~10-20 MB
const SAVED = "dm-saved"; // "Save for offline" (js/offline.js): kept until the drive is removed
// Same as savedTileKey in js/tiles.js (saved tiles are stored without OpenFreeMap's weekly version).
const savedTileKey = (url) => url.replace(/\/\d{8}_[^/]*\/(?=\d+\/\d+\/\d+\.\w+$)/, "/");
const isTileUrl = (path) => /\/\d+\/\d+\/\d+\.(pbf|mvt|png|jpg|webp)$/.test(path);
const SHELL = [
  "./",
  "index.html",
  "css/app.css",
  "js/app.js",
  "js/geo.js",
  "js/nav.js",
  "js/lead.js",
  "js/ratings.js",
  "js/tiles.js",
  "js/offline.js",
  "js/pick.js",
  "js/construction.js",
  "manifest.webmanifest",
  "icons/icon-192.png",
  "icons/apple-touch-icon.png",
  "https://unpkg.com/maplibre-gl@5.24.1/dist/maplibre-gl.js",
  "https://unpkg.com/maplibre-gl@5.24.1/dist/maplibre-gl.css",
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith("dm-shell-") && k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

async function cacheFirst(req, cacheName) {
  const cache = await caches.open(cacheName);
  const hit = await cache.match(req);
  if (hit) return hit;
  const res = await fetch(req);
  if (res.ok) cache.put(req, res.clone());
  return res;
}

const fromSaved = async (key) => (await caches.open(SAVED)).match(key, { ignoreSearch: true });

// Map tiles, fonts and icons (fixed URLs): seen before, then saved for offline (tiles: any week's version), then the network.
let tilePuts = 0;
async function tile(req) {
  const cache = await caches.open(TILES);
  const hit = (await cache.match(req)) || (await fromSaved(savedTileKey(req.url)));
  if (hit) return hit;
  const res = await fetch(req);
  if (res.ok) cache.put(req, res.clone()).then(() => { if (++tilePuts % 50 === 1) trimTiles(); });
  return res;
}

// Oldest first (the Cache API keeps insertion order). Styles and fonts aren't counted or dropped.
async function trimTiles() {
  const cache = await caches.open(TILES);
  const tiles = (await cache.keys()).filter((r) => isTileUrl(new URL(r.url).pathname));
  await Promise.all(tiles.slice(0, Math.max(0, tiles.length - TILE_LIMIT)).map((r) => cache.delete(r)));
}

async function networkFirst(req, cacheName, waitMs = 0) {
  const cache = await caches.open(cacheName);
  const net = fetch(req).then((res) => { if (res.ok) cache.put(req, res.clone()); return res; });
  try {
    // waitMs: on a weak signal, use the saved copy after this long (the new one is still saved when it arrives)
    return waitMs ? await Promise.race([net, new Promise((_, no) => setTimeout(() => no(new Error("slow")), waitMs))]) : await net;
  } catch {
    const hit = (await cache.match(req, { ignoreSearch: true })) || (await fromSaved(req));
    if (hit) return hit;
    return net; // nothing saved yet: keep waiting for the network (or fail if offline)
  }
}

async function staleWhileRevalidate(req, cacheName) {
  const cache = await caches.open(cacheName);
  const hit = await cache.match(req);
  const fresh = fetch(req).then((res) => { if (res.ok) cache.put(req, res.clone()); return res; })
    .catch(async () => hit || (await fromSaved(req)) || Response.error());
  return hit || fresh;
}

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);

  if (url.hostname === "tiles.openfreemap.org") {
    if (req.cache === "no-store") return; // "Save for offline" downloading: js/offline.js stores it itself
    // Styles and TileJSON (no file extension) change weekly; tiles are versioned by URL, fonts and icons don't change.
    e.respondWith(/\.\w+$/.test(url.pathname) ? tile(req) : staleWhileRevalidate(req, TILES));
    return;
  }
  if (url.hostname === "unpkg.com") { e.respondWith(cacheFirst(req, VERSION)); return; }
  if (url.origin === self.location.origin) {
    // Loop data: always try for the newest, fall back to the saved copy.
    if (url.pathname.includes("/data/")) { e.respondWith(networkFirst(req, VERSION)); return; }
    // App files: newest when online, so an update shows the next time the app opens, not the time after.
    e.respondWith(networkFirst(req, VERSION, 3000));
  }
});
