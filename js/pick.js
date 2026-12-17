// "What should I drive today?": picks drives that fit the time you have. Pure functions, no DOM.

export const RECENT_DAYS = 30; // driven within this many days counts as "driven recently"
const DAY_MS = 24 * 3600 * 1000;

// Whole trip in minutes: there, the drive, and home again.
// Loops: approach out and the same back. Stretches: to the nearer end, along it, back along it, home from that end.
// rev = start a stretch from its far end because that end is nearer home.
export function tripPlan(d) {
  if (d.kind === "stretch") {
    const a = d.approachMin ?? Infinity, b = d.approachEndMin ?? Infinity;
    const rev = b < a;
    const near = Math.min(a, b);
    if (!Number.isFinite(near) || d.loopMin == null) return null;
    return { approach: near, total: near * 2 + d.loopMin + (d.backMin ?? d.loopMin), rev };
  }
  if (d.approachMin == null || d.loopMin == null) return null;
  // A one-way day trip comes home from its far end.
  const home = d.dayTrip ? d.approachEndMin ?? d.approachMin : d.approachMin;
  return { approach: d.approachMin, total: d.approachMin + d.loopMin + home, rev: false };
}

// The list's two sliders (180 = any). A day trip is long on purpose: the drive-length slider doesn't hide it.
// A drive with an "area" (e.g. "Spring, TX") is for when you're staying there: far from home on purpose, so "any" shows it.
export const SLIDER_ANY = 180, APPROACH_CAP = 185;
export function fitsLimits(d, { loopMax, approachMax }) {
  const long = loopMax >= SLIDER_ANY || d.dayTrip || d.loopMin <= loopMax;
  if (d.area && approachMax >= SLIDER_ANY) return long;
  return long && (d.approachMin ?? 0) <= (approachMax >= SLIDER_ANY ? APPROACH_CAP : approachMax);
}

// 0 = never driven, 1 = not driven in RECENT_DAYS, 2 = driven recently.
export function freshness(lastMs, now) {
  if (lastMs == null) return 0;
  return now - lastMs > RECENT_DAYS * DAY_MS ? 1 : 2;
}

// Ranked picks that fit `budgetMin`, best first.
// opts: now (ms), budgetMin, lastDriven { id: ms of last full drive }, allowDark,
//       sunset: Date | null | (drive) => Date | null (today's sunset; null = none left today).
// A drive must be home before sunset unless allowDark. Then: never driven, then not driven lately,
// then driven lately; within each, more Curves first, then the least recently driven, then less
// of the time spent getting there.
export function rankPicks(drives, { now, budgetMin, lastDriven = {}, allowDark = false, sunset = null }) {
  const out = [];
  for (const d of drives) {
    if (d.kind === "stretch" && d.qualifies === false) continue;
    const plan = tripPlan(d);
    if (!plan || plan.total > budgetMin) continue;
    const homeBy = now + plan.total * 60000;
    const set = typeof sunset === "function" ? sunset(d) : sunset;
    const setMs = set == null ? null : +set;
    if (!allowDark && (setMs == null || homeBy > setMs)) continue;
    const last = lastDriven[d.id] ?? null;
    out.push({ drive: d, ...plan, homeBy, last, fresh: freshness(last, now), afterDark: setMs == null || homeBy > setMs });
  }
  return out.sort((x, y) =>
    x.fresh - y.fresh ||
    (y.drive.twisty ?? 0) - (x.drive.twisty ?? 0) ||
    (x.last ?? 0) - (y.last ?? 0) ||
    x.approach / x.total - y.approach / y.total ||
    (x.drive.order ?? 0) - (y.drive.order ?? 0));
}

// One line for the card: "Not driven yet · Curves 4 · Home by 5:40 PM".
export function pickReason(p, { fmtClock, fmtDay }) {
  const parts = [p.last == null ? "Not driven yet" : `Last driven ${fmtDay(p.last)}`];
  if (p.drive.twisty) parts.push(`Curves ${p.drive.twisty}`);
  parts.push(`home by ${fmtClock(new Date(p.homeBy))}${p.afterDark ? ", after dark" : ""}`);
  return parts.join(" · ");
}
