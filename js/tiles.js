// Offline maps: which map tiles a drive needs, and about how much space they take.
// Pure functions, no DOM, so they run in Node tests (tests/tiles.test.mjs).
// Tile ids are "z/x/y" strings (XYZ scheme, the same numbers OpenFreeMap uses in its URLs).

// The drive view sits at zoom 13.6–15.2 (zoomFor in app.js). MapLibre draws that from z13 and z14
// tiles (OpenFreeMap stops at 14 and stretches z14 beyond it); z12 fills the far end of the tilted view.
export const DRIVE_ZOOMS = [12, 13, 14];
export const CORRIDOR_M = 1000; // each side of the road
export const MAX_TILES = 2900; // OpenFreeMap asks for at most 3,000 tiles per download the user starts
// The loop page's map on a phone (CSS px, fitRoute padding): picks the one overview zoom to save.
export const OVERVIEW_VIEW = { width: 340, height: 380, pad: 40 };
// Average size of an OpenFreeMap vector tile along our drives, by zoom (all 28 drives, Dec 2026;
// rural tiles are small, town tiles 3-5x bigger). Only for the estimate shown before saving:
// the real size is counted as tiles arrive.
export const AVG_TILE_BYTES = { 6: 200000, 7: 160000, 8: 100000, 9: 100000, 10: 40000, 11: 25000, 12: 13000, 13: 8000, 14: 7000 };

const M_PER_DEG_LAT = 111320;

export function tileXY(lng, lat, z) {
  const n = 2 ** z;
  const x = Math.floor(((lng + 180) / 360) * n);
  const r = (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180;
  const y = Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * n);
  return [Math.min(n - 1, Math.max(0, x)), Math.min(n - 1, Math.max(0, y))];
}

// Every tile at zoom z touching the box [w, s, e, n].
export function bboxTiles([w, s, e, n], z) {
  const [x0, y0] = tileXY(w, n, z);
  const [x1, y1] = tileXY(e, s, z);
  const out = [];
  for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) out.push(`${z}/${x}/${y}`);
  return out;
}

// Points along the line no more than stepM apart (straight-line interpolation is fine at this scale).
export function densify(coords, stepM = 250) {
  const out = [];
  for (let i = 0; i < coords.length; i++) {
    const a = coords[i];
    out.push(a);
    const b = coords[i + 1];
    if (!b) break;
    const kx = M_PER_DEG_LAT * Math.cos((a[1] * Math.PI) / 180);
    const d = Math.hypot((b[0] - a[0]) * kx, (b[1] - a[1]) * M_PER_DEG_LAT);
    const n = Math.ceil(d / stepM);
    for (let k = 1; k < n; k++) out.push([a[0] + ((b[0] - a[0]) * k) / n, a[1] + ((b[1] - a[1]) * k) / n]);
  }
  return out;
}

// Tiles at zoom z within bufferM of the route.
export function corridorTiles(coords, z, bufferM = CORRIDOR_M) {
  const set = new Set();
  // Step well under the buffer so the squares around consecutive points overlap.
  for (const [lng, lat] of densify(coords, Math.min(250, bufferM / 2))) {
    const dLat = bufferM / M_PER_DEG_LAT;
    const dLng = bufferM / (M_PER_DEG_LAT * Math.cos((lat * Math.PI) / 180));
    for (const t of bboxTiles([lng - dLng, lat - dLat, lng + dLng, lat + dLat], z)) set.add(t);
  }
  return [...set];
}

export function bboxOf(coords) {
  let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
  for (const [x, y] of coords) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
  return [w, s, e, n];
}

// The whole-number zoom MapLibre (512 px tiles) loads when fitting the box into the view.
export function fitZoom([w, s, e, n], { width, height, pad } = OVERVIEW_VIEW) {
  const mercY = (lat) => { const r = (lat * Math.PI) / 180; return (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2; };
  const dx = Math.max((e - w) / 360, 1e-9), dy = Math.max(mercY(s) - mercY(n), 1e-9);
  const z = Math.log2(Math.min((width - 2 * pad) / (dx * 512), (height - 2 * pad) / (dy * 512)));
  return Math.max(6, Math.min(12, Math.floor(z)));
}

// The tile list for one drive: the overview zoom over the route's box, then the corridor at the drive zooms.
// If that's over the download limit, the corridor narrows at z14 (the road's own tiles stay).
export function planTiles(coords, { zooms = DRIVE_ZOOMS, bufferM = CORRIDOR_M, maxTiles = MAX_TILES, view = OVERVIEW_VIEW } = {}) {
  const box = bboxOf(coords);
  const overview = fitZoom(box, view);
  const byZoom = {};
  byZoom[overview] = bboxTiles(box, overview);
  for (const z of zooms) if (z !== overview) byZoom[z] = corridorTiles(coords, z, bufferM);
  const count = () => Object.values(byZoom).reduce((a, t) => a + t.length, 0);
  const top = Math.max(...zooms);
  for (let b = bufferM / 2; count() > maxTiles && b >= 1; b /= 2) byZoom[top] = corridorTiles(coords, top, b);
  const tiles = Object.keys(byZoom).map(Number).sort((a, b) => a - b).flatMap((z) => byZoom[z]);
  return { tiles: tiles.slice(0, maxTiles), overview };
}

export function estimateBytes(tiles, avg = AVG_TILE_BYTES) {
  let sum = 0;
  for (const t of tiles) sum += avg[+t.slice(0, t.indexOf("/"))] ?? 10000;
  return sum;
}

// "About 6 MB", rounded the way a driver would say it. about=false for a measured size: "1.6 MB".
export function fmtSize(bytes, about = true) {
  const mb = bytes / 1e6;
  if (mb < 1) return about ? "Under 1 MB" : `${Math.max(0.1, Math.round(mb * 10) / 10)} MB`;
  return `${about ? "About " : ""}${mb < 10 ? Math.round(mb * 10) / 10 : Math.round(mb)} MB`;
}

export const tileUrl = (template, id) => {
  const [z, x, y] = id.split("/");
  return template.replace("{z}", z).replace("{x}", x).replace("{y}", y);
};

// OpenFreeMap puts a weekly version in tile URLs (/planet/20261122_124456_pt/14/x/y.pbf).
// Saved tiles are stored under the URL without it, so they still match after the map data updates.
// sw.js has a copy of this (service workers here can't import modules); keep them the same.
export const savedTileKey = (url) => url.replace(/\/\d{8}_[^/]*\/(?=\d+\/\d+\/\d+\.\w+$)/, "/");
