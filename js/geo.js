// Pure geometry and formatting helpers. No DOM access, so they run in Node tests too.
// Coordinates are always [lng, lat] (GeoJSON order).

const R = 6371008.8; // mean Earth radius, metres
const toRad = (d) => (d * Math.PI) / 180;
const toDeg = (r) => (r * 180) / Math.PI;

export const M_PER_MI = 1609.344;
export const FT_PER_M = 3.28084;

export function haversine(a, b) {
  const dLat = toRad(b[1] - a[1]);
  const dLng = toRad(b[0] - a[0]);
  const s =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a[1])) * Math.cos(toRad(b[1])) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(s)));
}

// Initial bearing a -> b, degrees clockwise from north, 0..360.
export function bearing(a, b) {
  const y = Math.sin(toRad(b[0] - a[0])) * Math.cos(toRad(b[1]));
  const x =
    Math.cos(toRad(a[1])) * Math.sin(toRad(b[1])) -
    Math.sin(toRad(a[1])) * Math.cos(toRad(b[1])) * Math.cos(toRad(b[0] - a[0]));
  return (toDeg(Math.atan2(y, x)) + 360) % 360;
}

export function angleDiff(a, b) {
  const d = Math.abs(((a - b) % 360 + 360) % 360);
  return d > 180 ? 360 - d : d;
}

export function compass(deg) {
  const names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
  return names[Math.round(((deg % 360) + 360) % 360 / 45) % 8];
}

// Keep only [number, number] pairs from any nested GeoJSON-ish structure, in order.
export function extractCoords(obj) {
  const out = [];
  const isPair = (v) =>
    Array.isArray(v) && v.length >= 2 && typeof v[0] === "number" && typeof v[1] === "number" &&
    Number.isFinite(v[0]) && Number.isFinite(v[1]);
  (function walk(v) {
    if (isPair(v)) { out.push([v[0], v[1]]); return; }
    if (Array.isArray(v)) { v.forEach(walk); return; }
    if (v && typeof v === "object") {
      if (v.type === "LineString" && Array.isArray(v.coordinates)) { v.coordinates.forEach(walk); return; }
      Object.values(v).forEach(walk);
    }
  })(obj);
  return out;
}

export function cumulative(coords) {
  const cum = new Float64Array(coords.length);
  for (let i = 1; i < coords.length; i++) cum[i] = cum[i - 1] + haversine(coords[i - 1], coords[i]);
  return cum;
}

// Point at a given distance along the line.
export function pointAt(coords, cum, dist) {
  if (dist <= 0) return coords[0].slice();
  const total = cum[cum.length - 1];
  if (dist >= total) return coords[coords.length - 1].slice();
  let lo = 0, hi = cum.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (cum[mid] <= dist) lo = mid; else hi = mid; }
  const seg = cum[hi] - cum[lo] || 1;
  const t = (dist - cum[lo]) / seg;
  return [coords[lo][0] + (coords[hi][0] - coords[lo][0]) * t, coords[lo][1] + (coords[hi][1] - coords[lo][1]) * t];
}

// n points at k/(n+1) of the total distance, k = 1..n.
export function evenSamples(coords, n) {
  const cum = cumulative(coords);
  const total = cum[cum.length - 1];
  const pts = [];
  for (let k = 1; k <= n; k++) pts.push(pointAt(coords, cum, (total * k) / (n + 1)));
  return pts;
}

export function downsample(coords, max) {
  if (coords.length <= max) return coords;
  const step = (coords.length - 1) / (max - 1);
  const out = [];
  for (let i = 0; i < max; i++) out.push(coords[Math.round(i * step)]);
  return out;
}

// Project a point onto segment a-b in a local flat frame (metres). Returns {t, dist, point}.
export function projectOnSegment(p, a, b) {
  const kx = Math.cos(toRad(p[1])) * (Math.PI / 180) * R;
  const ky = (Math.PI / 180) * R;
  const ax = (a[0] - p[0]) * kx, ay = (a[1] - p[1]) * ky;
  const bx = (b[0] - p[0]) * kx, by = (b[1] - p[1]) * ky;
  const dx = bx - ax, dy = by - ay;
  const len2 = dx * dx + dy * dy;
  let t = len2 ? -(ax * dx + ay * dy) / len2 : 0;
  t = Math.max(0, Math.min(1, t));
  const px = ax + dx * t, py = ay + dy * t;
  return { t, dist: Math.hypot(px, py), point: [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t] };
}

export function bbox(coords) {
  let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
  for (const [x, y] of coords) { if (x < w) w = x; if (x > e) e = x; if (y < s) s = y; if (y > n) n = y; }
  return [w, s, e, n];
}

// ---------- Formatting ----------

export function fmtDuration(min) {
  min = Math.round(min);
  const h = Math.floor(min / 60), m = min % 60;
  if (!h) return `${m} min`;
  return m ? `${h} h ${m} min` : `${h} h`;
}

export function fmtMiles(m) {
  const mi = m / M_PER_MI;
  return mi >= 10 ? `${Math.round(mi)} mi` : `${mi.toFixed(1)} mi`;
}

// Short distance for turn banners: feet under ~0.1 mi, then tenths of a mile.
export function fmtShort(m) {
  const ft = m * FT_PER_M;
  if (ft < 528) return `${Math.max(50, Math.round(ft / 50) * 50)} ft`;
  return fmtMiles(m);
}

// Words for speech: "half a mile", "500 feet", "2 miles".
export function spokenDistance(m) {
  const ft = m * FT_PER_M;
  if (ft < 1000) return `${Math.max(100, Math.round(ft / 100) * 100)} feet`;
  const mi = m / M_PER_MI;
  if (mi < 0.35) return "a quarter mile";
  if (mi < 0.7) return "half a mile";
  if (mi < 1.25) return "1 mile";
  return `${Math.round(mi)} miles`;
}

// ---------- Exports: Google Maps link and GPX ----------

const ll = (p) => `${p[1].toFixed(5)},${p[0].toFixed(5)}`;

// For a one-way route pass `end`; a loop ends where it starts.
export function exactMapsUrl(start, coords, end = start) {
  const pins = evenSamples(coords, 8);
  const waypoints = [start, ...pins].map(ll).join("%7C");
  return `https://www.google.com/maps/dir/?api=1&destination=${ll(end)}&waypoints=${waypoints}&travelmode=driving`;
}

export function townMapsUrl(loop) {
  const enc = (s) => encodeURIComponent(s).replace(/%20/g, "+");
  const pts = [loop.start, ...loop.via].map(ll).join("%7C");
  return `https://www.google.com/maps/dir/?api=1&destination=${enc(loop.startName)}&waypoints=${pts}&travelmode=driving`;
}

export function directionsToUrl(point, label, apple) {
  if (apple) return `https://maps.apple.com/?daddr=${ll(point)}&q=${encodeURIComponent(label)}&dirflg=d`;
  return `https://www.google.com/maps/dir/?api=1&destination=${ll(point)}&travelmode=driving`;
}

export function xmlEscape(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" }[c]));
}

export function buildGpx(name, coords) {
  const pts = coords.map((p) => `    <trkpt lat="${p[1].toFixed(6)}" lon="${p[0].toFixed(6)}"/>`).join("\n");
  return `<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="Drive Mode" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><name>${xmlEscape(name)}</name><trkseg>
${pts}
  </trkseg></trk>
</gpx>
`;
}

// Sun altitude in degrees at a time and place (NOAA approximation, good to ~0.5°).
export function sunAltitude(date, lng, lat) {
  const d = date.getTime() / 86400000 - 10957.5; // days since J2000.0
  const g = toRad((357.529 + 0.98560028 * d) % 360); // mean anomaly
  const q = (280.459 + 0.98564736 * d) % 360; // mean longitude
  const L = toRad(q + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g)); // ecliptic longitude
  const e = toRad(23.439 - 0.00000036 * d); // obliquity
  const dec = Math.asin(Math.sin(e) * Math.sin(L));
  const ra = Math.atan2(Math.cos(e) * Math.sin(L), Math.cos(L));
  const gmst = (18.697374558 + 24.06570982441908 * d) % 24; // hours
  const ha = toRad(gmst * 15 + lng) - ra; // local hour angle
  const la = toRad(lat);
  return toDeg(Math.asin(Math.sin(la) * Math.sin(dec) + Math.cos(la) * Math.cos(dec) * Math.cos(ha)));
}

// "Dark enough for night colors": sun below ~3° (about 15 min before sunset to 15 min after sunrise).
export const isDark = (date, lng, lat) => sunAltitude(date, lng, lat) < 3;

// Metres of road a route drives out and then back, from the build's spur list.
// Spurs can overlap (a long out-and-back with smaller ones inside it), so merge them first.
export function repeatedMeters(spurs = []) {
  const runs = spurs.map((s) => [s.atM ?? 0, (s.atM ?? 0) + s.lengthM]).sort((a, b) => a[0] - b[0]);
  let total = 0, end = -Infinity;
  for (const [a, b] of runs) {
    if (b <= end) continue;
    total += b - Math.max(a, end);
    end = b;
  }
  return total;
}

// Today's sunrise and sunset (as Dates) at a place, for the device's local calendar day of `date`.
// Either can be null in polar summer/winter. Accurate to about a minute.
export function sunTimes(date, lng, lat) {
  const h0 = -0.833; // sun's upper edge on the horizon, with refraction
  const day = new Date(date); day.setHours(0, 0, 0, 0);
  const alt = (t) => sunAltitude(new Date(t), lng, lat) - h0;
  const refine = (a, b) => { for (let k = 0; k < 20; k++) { const m = (a + b) / 2; if ((alt(a) < 0) === (alt(m) < 0)) a = m; else b = m; } return new Date(Math.round((a + b) / 2)); };
  let rise = null, set = null;
  const step = 10 * 60000, end = day.getTime() + 24 * 3600000;
  for (let t = day.getTime(); t < end; t += step) {
    const a = alt(t), b = alt(t + step);
    if (a < 0 && b >= 0 && !rise) rise = refine(t, t + step);
    if (a >= 0 && b < 0 && !set) set = refine(t, t + step);
  }
  return { rise, set };
}

// Posted speed limit (mph) at `along` metres, from the build's [[startM, endM, mph], ...] list; null if unknown.
export function limitAt(limits, along) {
  if (!limits?.length || along == null) return null;
  let lo = 0, hi = limits.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1, [a, b, mph] = limits[mid];
    if (along < a) hi = mid - 1;
    else if (along > b) lo = mid + 1;
    else return mph;
  }
  return null;
}
