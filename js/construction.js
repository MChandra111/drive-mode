// The construction heads-up on a drive's page. Pure, so it runs in Node tests too.
// Data: data/construction.json, written by scripts/construction.py when the site is published (daily).
import { M_PER_MI } from "./geo.js";

export const STALE_MS = 4 * 24 * 3600 * 1000; // older than this, say nothing rather than something wrong

const list = (xs) => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs.at(-1)}`);

// "Construction on FM 1827 (miles 25–27) and FM 2933 (miles 34–37), as of Dec 12. ..." or null.
// file: the route file's name ("loop-melissa", "stretch-fm455-rev"). Road names come back unescaped.
export function constructionNote(doc, file, now, fmtDay) {
  const at = Date.parse(doc?.checkedAt ?? "");
  const works = doc?.routes?.[file];
  if (!Number.isFinite(at) || now - at > STALE_MS || !works?.length) return null;
  const roads = new Map();
  for (const w of works) {
    const a = Math.floor(w.fromM / M_PER_MI), z = Math.max(a + 1, Math.ceil(w.toM / M_PER_MI));
    const key = w.road || "part of this drive";
    const spans = roads.get(key) ?? roads.set(key, []).get(key);
    const last = spans.at(-1);
    if (last && a <= last[1]) last[1] = Math.max(last[1], z); else spans.push([a, z]);
  }
  const parts = [...roads].map(([road, spans]) => `${road} (miles ${list(spans.map(([a, z]) => `${a}–${z}`))})`);
  return `Construction reported on ${list(parts)}, as of ${fmtDay(at)}. Watch for loose gravel and lane closures.`;
}
