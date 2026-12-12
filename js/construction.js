// The construction heads-up on a drive's page. Pure, so it runs in Node tests too.
// Data: data/construction.json, written by scripts/construction.py when the site is published (four times a day).
import { M_PER_MI } from "./geo.js";

export const STALE_MS = 4 * 24 * 3600 * 1000; // older than this, say nothing rather than something wrong

const list = (xs) => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs.at(-1)}`);

// "Construction reported on FM 1827 (miles 25–27, last listed Dec 10) and FM 2933 (miles 34–37), as of Dec 12. ..." or null.
// Works stay for a few days after TomTom stops listing them (seenAt is when it last did).
// file: the route file's name ("loop-melissa", "stretch-fm455-rev"). Road names come back unescaped.
export function constructionNote(doc, file, now, fmtDay) {
  const at = Date.parse(doc?.checkedAt ?? "");
  const works = doc?.routes?.[file];
  if (!Number.isFinite(at) || now - at > STALE_MS || !works?.length) return null;
  const roads = new Map(); // road -> { spans, seen }, in driving order
  for (const w of works) {
    const a = Math.floor(w.fromM / M_PER_MI), z = Math.max(a + 1, Math.ceil(w.toM / M_PER_MI));
    const key = w.road || "part of this drive";
    const r = roads.get(key) ?? roads.set(key, { spans: [], seen: 0 }).get(key);
    const { spans } = r;
    r.seen = Math.max(r.seen, Date.parse(w.seenAt ?? "") || at);
    const last = spans.at(-1);
    if (last && a <= last[1]) last[1] = Math.max(last[1], z); else spans.push([a, z]);
  }
  const parts = [...roads].map(([road, { spans, seen }]) => {
    const older = fmtDay(seen) !== fmtDay(at) ? `, last listed ${fmtDay(seen)}` : "";
    return `${road} (miles ${list(spans.map(([a, z]) => `${a}–${z}`))}${older})`;
  });
  return `Construction reported on ${list(parts)}, as of ${fmtDay(at)}. Watch for loose gravel and lane closures.`;
}
