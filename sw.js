// Offline support. Bump VERSION when you change app files so phones pick up the update.
const VERSION = "dm-shell-v16";
const TILES = "dm-tiles"; // shared with js/app.js "Save map for offline"
const SHELL = [
  "./",
  "index.html",
  "css/app.css",
  "js/app.js",
  "js/geo.js",
  "js/nav.js",
  "js/ratings.js",
  "js/pick.js",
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

async function networkFirst(req, cacheName, waitMs = 0) {
  const cache = await caches.open(cacheName);
  const net = fetch(req).then((res) => { if (res.ok) cache.put(req, res.clone()); return res; });
  try {
    // waitMs: on a weak signal, use the saved copy after this long (the new one is still saved when it arrives)
    return waitMs ? await Promise.race([net, new Promise((_, no) => setTimeout(() => no(new Error("slow")), waitMs))]) : await net;
  } catch {
    const hit = await cache.match(req, { ignoreSearch: true });
    if (hit) return hit;
    return net; // nothing saved yet: keep waiting for the network (or fail if offline)
  }
}

async function staleWhileRevalidate(req, cacheName) {
  const cache = await caches.open(cacheName);
  const hit = await cache.match(req);
  const fresh = fetch(req).then((res) => { if (res.ok) cache.put(req, res.clone()); return res; }).catch(() => hit);
  return hit || fresh;
}

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);

  if (url.hostname === "tiles.openfreemap.org") {
    // Styles and TileJSON change weekly; tiles are versioned by URL.
    const isTile = /\.(pbf|mvt|png|jpg|webp)$/.test(url.pathname);
    e.respondWith(isTile ? cacheFirst(req, TILES) : staleWhileRevalidate(req, TILES));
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
