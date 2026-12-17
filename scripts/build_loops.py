#!/usr/bin/env python3
"""Build Drive Mode route data from TomTom Routing (locally or in the GitHub Action).

Two kinds of loops live in data/loops.json:
  * waypoint loops: start + via points, routed with routeType=thrilling, no tolls, no motorways;
  * GPX loops: imported from a .gpx file; the route follows your GPX line and TomTom adds the turns.

What a run does:
  1. Imports every .gpx in gpx-inbox/ as a new loop (name and start town filled in automatically)
     and moves the file to data/gpx/<id>.gpx.
  2. Builds data/routes/<id>.json (road line + spoken turns) for the loops it's asked to build,
     and updates loopMin / loopMi / roads / warnings in data/loops.json.
  3. Optionally re-times the drive from home (--home or DRIVE_MODE_HOME), never saving home anywhere.

Usage:
  export TOMTOM_KEY=your_key
  python3 scripts/build_loops.py                # import inbox + build everything
  python3 scripts/build_loops.py --pending      # import inbox + build only new or edited loops
  python3 scripts/build_loops.py --only loop-arbuckles
  python3 scripts/build_loops.py --home "-96.7970,32.7767"
  python3 scripts/build_loops.py --windingness high   # curvier roads for waypoint loops

Standard library only. A loop costs 5-8 requests (+1 with --home, +1 to name a GPX start town)
of TomTom's 2,500 free requests per day.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOOPS_FILE = ROOT / "data" / "loops.json"
ROUTES_DIR = ROOT / "data" / "routes"
GPX_DIR = ROOT / "data" / "gpx"
INBOX = ROOT / "gpx-inbox"
API = "https://api.tomtom.com/routing/1/calculateRoute/{locs}/json"
REVGEO = "https://api.tomtom.com/search/2/reverseGeocode/{lat:.6f},{lng:.6f}.json"
ALONG = "https://api.tomtom.com/search/2/searchAlongRoute/{query}.json"
FUEL_CATEGORY = 7311        # TomTom POI category: petrol/gas station
FUEL_MAX_DETOUR_S = 300     # only stations within ~5 min of the route
FUEL_PIECES = ((0, 0.52), (0.48, 1))  # gas is looked up in two open halves (see fuel_along)
TWISTY_STEPS = (20, 35, 50, 80)  # degrees of sequenced bend per mile for 2, 3, 4, 5 on the 1-5 scale
DRIVE_STEPS = (20, 30, 40, 55)  # the same for a whole drive, after the limits in drive_curves
MILE_CAP_DEG = 120      # the most any one mile adds to a drive's Curves
MILE_OFFSETS = 4
CAMP_WEIGHT = 0.25      # bends on campground and day-use park roads count this much
CURVY_MILE_DEG = 50     # a mile that turns this much is a curvy mile
CURVY_STEP_M = 100
CURVES_VERSION = 2      # bump when drive_curves or the campground check changes: re-scores saved routes, no rerouting
CAMP_NEAR_M = 400       # a road this close to campsites is a campground road, unless it's a numbered highway
CAMP_GAP_M = 800        # campground stretches this close together are one
CAMP_LEG_SHARE = 0.4    # a road (turn to turn) with this much of it by campsites counts whole
CAMP_MIN_M = 300        # shorter brushes with a campsite don't count
CAMP_QUERY = 'nwr[tourism~"^(camp_site|caravan_site|camp_pitch)$"]'
HIGHWAY_NO = re.compile(r"^(US|TX|OK|AR|LA|NM|KS|SH|SL|SR|FM|RM|I|County Hwy)-?\s?\d", re.I)  # not "Park Rd-20"
SEQUENCE_GAP_M = 300  # a bend counts toward Curves only with another bend this close (see bend_totals)
BUILD_VERSION = 9  # bump to force every loop to rebuild with --pending (4: no-repeat routes, gas, twistiness; 5/6: no U-turns; 7: sequenced Curves, jogs; 8: out-and-backs in pieces; 9: only adjacent pieces join)


def is_stretch(loop):
    return loop.get("kind") == "stretch"


def reversed_stretch(loop):
    """The same stretch driven the other way: ends swapped, via points reversed (and renumbered)."""
    n = len(loop["via"])
    flip = lambda vals: [n + 1 - v for v in vals or [] if isinstance(v, int)]
    return {**loop, "start": loop["end"], "end": loop["start"], "via": list(reversed(loop["via"])),
            "keepOutAndBack": flip(loop.get("keepOutAndBack")), "cutOutAndBack": flip(loop.get("cutOutAndBack"))}

LOOP_MIN, LOOP_MAX, APPROACH_MAX = 30, 165, 185  # minutes
DAY_TRIP_MAX = 480        # a drive marked "dayTrip": true in loops.json may run this long (a whole day out)
# Stretches: one road worth driving end to end, either way. The bar is high on purpose.
STRETCH_MIN = 15          # minutes one way, at least
STRETCH_MIN_CURVES = 4    # on the 1-5 Curves scale (town streets don't count)
STRETCH_APPROACH_MAX = 90 # minutes from home to the nearer end
APPROACH_AVOID = []       # the drive to the start may use toll roads and highways (the drives themselves skip tolls)
APPROACH_VERSION = 2      # bump to re-time every drive from home with --pending, without rerouting (2: tolls allowed)
NO_REPEAT_MAX_SLOWER = 1.25  # take the no-repeat route only if it's at most 25% slower than the plain one
UTURN_MANEUVERS = {"MAKE_UTURN", "TRY_MAKE_UTURN", "ROUNDABOUT_BACK"}  # ROUNDABOUT_BACK: all the way round and back
NO_UTURN_ROUNDS = 3   # reroute at most this many times to get rid of U-turns
UTURN_NEAR_M = 2500   # a turnaround this close to a stop is that stop's doing
UTURN_BACKOFF_M = 60  # move the stop this far before the junction where the dead end starts
UTURN_MOVE_MAX_M = 1500  # a stop this close to the junction is just badly placed: always move it back
UTURN_KEEP_CURVES = 3    # a longer out-and-back is kept if its road rates this or more on the 1-5 Curves scale
# ...or if it leads somewhere worth seeing, per OpenStreetMap (free; no TomTom requests). Mirrors are tried in turn.
OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter")
SCENERY_RADIUS_M = 500
SPUR_PIECE_GAP_M = 1500  # out-and-back pieces this close, out and back, are one out-and-back (see find_spurs)
JOG_GAP_M = 150         # a jog: the route leaves a road and rejoins it within this distance of where it left...
JOG_DETOUR_M = (60, 4000)  # ...after this much driving, still heading the same way (60 m: a loop round a private drive or lot)
UTURN_ENDS_MAX_M = 600  # the start/finish may move only this far: drivers are sent to the loop's start pin
SKIP_TYPES = {"LOCATION_WAYPOINT", "LOCATION_DEPARTURE"}
SKIP_MANEUVERS = {"WAYPOINT_LEFT", "WAYPOINT_RIGHT", "WAYPOINT_REACHED", "DEPART"}
FIDELITY_OK = 0.95      # share of the GPX line the built route must stay within FIDELITY_M of
FIDELITY_M = 40.0
STATE_ABBR = {"Texas": "TX", "Oklahoma": "OK", "Arkansas": "AR", "Louisiana": "LA", "New Mexico": "NM", "Kansas": "KS"}


# ---------------------------------------------------------------- reporting
IN_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"
_summary: list[str] = []


def gh(level, msg):
    """In GitHub Actions, also raise an annotation so it shows on the run page without opening logs."""
    if IN_ACTIONS:
        print(f"::{level}::{msg.replace(chr(10), ' ')}")
    _summary.append(f"- {'❌' if level == 'error' else '⚠️'} {msg}")


def write_summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------- geometry
def haversine(a, b):
    r = 6371008.8
    la1, la2 = math.radians(a[1]), math.radians(b[1])
    dla, dlo = la2 - la1, math.radians(b[0] - a[0])
    s = math.sin(dla / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dlo / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(s)))


def bearing(a, b):
    la1, la2 = math.radians(a[1]), math.radians(b[1])
    dlo = math.radians(b[0] - a[0])
    y = math.sin(dlo) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dlo)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def line_length(coords):
    return sum(haversine(a, b) for a, b in zip(coords, coords[1:]))


def resample(coords, step=25.0):
    """Points every `step` metres along the line: ((lng, lat), distance along, heading)."""
    out, carry, total = [], 0.0, 0.0
    for a, b in zip(coords, coords[1:]):
        seg = haversine(a, b)
        if seg == 0:
            continue
        hdg = bearing(a, b)
        d = carry
        while d < seg:
            t = d / seg
            out.append(((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), total + d, hdg))
            d += step
        carry = d - seg
        total += seg
    if coords:
        out.append(((coords[-1][0], coords[-1][1]), total, out[-1][2] if out else 0.0))
    return out


def bends(coords, step=10.0, arm=3, corner=45.0, smooth=3, min_rate=0.4, min_bend=15.0):
    """The individual bends in a road: runs of heading change in one direction, as
    [(start_m, end_m, degrees)], plus the miles measured. Sharp corners (junction turns, U-turns)
    are masked out so grid farm roads don't count, and headings come from 60 m chords so 1 m GPS
    jitter on straight roads doesn't add up. Bends under min_bend degrees are ignored."""
    p = [q for q, _, _ in resample(coords, step)]
    n = len(p)
    if n < 2 * arm + 2:
        return [], 0.0
    sd = lambda a, b: (b - a + 180) % 360 - 180
    mask = [False] * n
    for i in range(arm, n - arm):
        if abs(sd(bearing(p[i - arm], p[i]), bearing(p[i], p[i + arm]))) > corner:
            for j in range(max(0, i - arm - 1), min(n, i + arm + 2)):
                mask[j] = True
    h = [bearing(p[i - smooth], p[i + smooth]) if smooth <= i < n - smooth and p[i - smooth] != p[i + smooth] else None
         for i in range(n)]
    out, cur = [], None
    for i in range(1, n):
        d = 0.0 if h[i] is None or h[i - 1] is None or mask[i] or mask[i - 1] else sd(h[i - 1], h[i])
        sign = (d > 0) - (d < 0)
        if abs(d) >= min_rate and cur and cur[3] == sign:
            cur[1], cur[2] = i * step, cur[2] + abs(d)
        else:
            if cur and cur[2] >= min_bend:
                out.append(tuple(cur[:3]))
            cur = [i * step, i * step, abs(d), sign] if abs(d) >= min_rate else None
    if cur and cur[2] >= min_bend:
        out.append(tuple(cur[:3]))
    return out, n * step / 1609.344


def bend_totals(coords, gap=SEQUENCE_GAP_M, **kw):
    """Degrees of bend that come in sequences, and the miles measured. A bend counts only if
    another bend starts or ends within `gap` metres of it, so a road that is straight apart from
    the odd dogleg or gentle sweeper doesn't add up to "curvy" over enough miles."""
    bs, miles = bends(coords, **kw)
    deg = sum(b[2] for i, b in enumerate(bs)
              if (i > 0 and b[0] - bs[i - 1][1] <= gap) or (i + 1 < len(bs) and bs[i + 1][0] - b[1] <= gap))
    return deg, miles


def bend_per_mile(coords, **kw):
    deg, miles = bend_totals(coords, **kw)
    return deg / miles if miles else 0.0


def twisty_score(coords, sections=()):
    """1 (mostly straight) to 5 (very twisty). Town stretches (TomTom 'urban' sections) are left out:
    curvy subdivision streets aren't what anyone means by a twisty drive."""
    urban = [(s["startPointIndex"], s["endPointIndex"]) for s in sections
             if s.get("sectionType") == "URBAN" and "startPointIndex" in s and "endPointIndex" in s]
    runs, run = [], []
    for i, c in enumerate(coords):
        if any(a <= i <= b for a, b in urban):
            if len(run) > 1:
                runs.append(run)
            run = [c]  # keep the boundary point so the next rural run starts where town ended
        else:
            run.append(c)
    if len(run) > 1:
        runs.append(run)
    deg = miles = 0.0
    for r in runs:
        d, m = bend_totals(r)
        deg, miles = deg + d, miles + m
    if miles < 0.2 * line_length(coords) / 1609.344:  # nearly all town: score the whole thing
        deg, miles = bend_totals(coords)
    b = deg / miles if miles else 0.0
    return 1 + sum(b >= t for t in TWISTY_STEPS)


def within(spans, m):
    return any(a <= m <= z for a, z in spans)


def drive_curves(coords, urban=(), camps=(), repeats=()):
    """How curvy a whole drive is: (rating 1-5, degrees of bend per mile after the limits, curvy miles).
    `urban`, `camps` and `repeats` are [[startM, endM], ...] along the route.
      - Bends in town don't count, but town miles do: they're part of the drive (unless it's nearly all town).
      - A bend on a campground or day-use park road counts CAMP_WEIGHT as much: it's a slow road past tents and RVs.
      - The way back over an out-and-back (`repeats`) adds no bends, but its miles still count.
      - No mile adds more than MILE_CAP_DEG, so one very twisty mile can't pay for many straight ones.
    Curvy miles: road where the mile around you turns CURVY_MILE_DEG or more, by the same rules."""
    mi = 1609.344
    total = line_length(coords)
    rural = lambda m: not within(urban, m)
    steps = [(k + 0.5) * CURVY_STEP_M for k in range(int(total / CURVY_STEP_M))]
    if not steps:
        return 1, 0.0, 0.0
    if sum(rural(m) for m in steps) < 0.2 * len(steps):  # nearly all town: score the whole thing
        urban = ()
    bs, _ = bends(coords)
    bs = [b for b in bs if not within(urban, (b[0] + b[1]) / 2)]
    found = []
    for i, (a, z, deg) in enumerate(bs):
        if (i > 0 and a - bs[i - 1][1] <= SEQUENCE_GAP_M) or (i + 1 < len(bs) and bs[i + 1][0] - z <= SEQUENCE_GAP_M):
            m = (a + z) / 2
            found.append((m, 0.0 if within(repeats, m) else deg * (CAMP_WEIGHT if within(camps, m) else 1.0)))
    capped = 0.0
    for k in range(MILE_OFFSETS):  # averaged over a few places to start counting miles, so where they fall doesn't matter
        miles = {}
        for m, deg in found:
            i = int(m / mi + k / MILE_OFFSETS)
            miles[i] = miles.get(i, 0.0) + deg
        capped += sum(min(d, MILE_CAP_DEG) for d in miles.values()) / MILE_OFFSETS
    rate = capped / (total / mi)
    curvy = sum(rural(m) and not within(repeats, m) and sum(d for at, d in found if abs(at - m) <= mi / 2) >= CURVY_MILE_DEG
                for m in steps) * CURVY_STEP_M / mi
    return 1 + sum(rate >= t for t in DRIVE_STEPS), round(rate, 1), round(curvy, 1)


def thin(coords, min_gap_m):
    """Drop points closer than min_gap_m to the previous kept point (always keep the last)."""
    if not coords:
        return []
    out = [coords[0]]
    for p in coords[1:]:
        if haversine(out[-1], p) >= min_gap_m:
            out.append(p)
    if out[-1] != coords[-1]:
        out.append(coords[-1])
    return out


def every(coords, spacing_m):
    """Points spaced ~spacing_m apart along the line, excluding both ends."""
    pts = [p for p, d, _ in resample(coords, spacing_m)]
    return pts[1:-1]


class Grid:
    """Tiny spatial index for 'is anything within N metres of this point'."""
    def __init__(self, pts, cell=0.0005):
        self.cell, self.cells = cell, {}
        for p in pts:
            self.cells.setdefault((int(p[0] // cell), int(p[1] // cell)), []).append(p)

    def near(self, p, metres):
        cx, cy = int(p[0] // self.cell), int(p[1] // self.cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for q in self.cells.get((cx + dx, cy + dy), ()):
                    if haversine(p, q) <= metres:
                        return True
        return False


def fidelity(reference, built, metres=FIDELITY_M):
    """How closely two lines match: min of (share of reference near built, share of built near reference)."""
    ref = [p for p, _, _ in resample(reference, 100)]
    out = [p for p, _, _ in resample(built, 100)]
    if not ref or not out:
        return 0.0
    g_built = Grid([p for p, _, _ in resample(built, 10)])
    g_ref = Grid([p for p, _, _ in resample(reference, 10)])
    a = sum(g_built.near(p, metres) for p in ref) / len(ref)
    b = sum(g_ref.near(p, metres) for p in out) / len(out)
    return min(a, b)


def find_spurs(coords, via, step=25.0, near_m=20.0, min_gap_m=200.0, min_len_m=150.0):
    """Stretches the route drives out and then back over in the opposite direction."""
    samples = resample(coords, step)[:-1]
    if not samples:
        return []
    cell = 0.0003
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (p, _, _) in enumerate(samples):
        grid.setdefault((int(p[0] / cell), int(p[1] / cell)), []).append(i)

    partner = [None] * len(samples)
    for i, (p, d, h) in enumerate(samples):
        cx, cy = int(p[0] / cell), int(p[1] / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((cx + dx, cy + dy), ()):
                    q, dj, hj = samples[j]
                    if abs(dj - d) < min_gap_m:
                        continue
                    diff = abs((h - hj + 180) % 360 - 180)
                    if diff > 150 and haversine(p, q) < near_m:
                        if partner[i] is None or abs(dj - d) < abs(partner[i] - d):
                            partner[i] = dj

    spurs, run = [], []
    for i, (p, d, _) in enumerate(samples):
        if partner[i] is not None and partner[i] > d:
            run.append(i)
            continue
        if run:
            spurs.append(run)
            run = []
    if run:
        spurs.append(run)

    # One out-and-back can come in pieces: a stretch where the way out and the way back use different
    # lanes or a parallel street breaks the run. A piece whose way back falls inside an earlier piece's
    # is part of it: merge them, keeping the innermost end as the tip.
    # Only pieces that sit right next to each other both ways (a short parallel stretch out, the same
    # short stretch back) are one out-and-back. A loop that reuses two separate bits of road is not.
    merged = []
    for run in spurs:
        if merged:
            prev = merged[-1]
            gap_out = samples[run[0]][1] - samples[prev[-1]][1]
            gap_back = partner[prev[-1]] - partner[run[0]]
            if partner[run[0]] <= partner[prev[0]] and 0 <= gap_back <= SPUR_PIECE_GAP_M and gap_out <= SPUR_PIECE_GAP_M:
                merged[-1] = prev + run
                continue
        merged.append(run)

    result = []
    for run in merged:
        length = samples[run[-1]][1] - samples[run[0]][1] + step
        if length < min_len_m:
            continue
        end = samples[run[-1]][1] + step
        tip_m = (end + partner[run[-1]]) / 2  # midway round the far end (a lollipop's tip is its loop)
        if samples[run[0]][1] < 2500 and partner[run[0]] > samples[-1][1] - 2500:
            tip_m = end  # the start and finish share this stretch: it ends where the loop proper begins
        tip = point_along(coords, tip_m)
        nearest = None
        if via:
            k, v = min(enumerate(via), key=lambda kv: haversine(tip, kv[1]))
            if haversine(tip, v) < 2500:
                nearest = k + 1
        result.append({"lengthM": round(length), "atM": round(samples[run[0]][1]), "backM": round(partner[run[0]]),
                       "endM": round(end), "tipM": round(tip_m),
                       "tip": [round(tip[0], 5), round(tip[1], 5)], "nearVia": nearest})
    return result


# ---------------------------------------------------------------- GPX
def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_gpx(text):
    """GPX text -> (name or None, [[lng, lat], ...]). Uses track points, else route points, else waypoints."""
    root = ET.fromstring(text)
    name = None
    for el in root.iter():
        if _local(el.tag) == "name" and el.text and el.text.strip():
            name = el.text.strip()
            break

    def pts(tag):
        out = []
        for el in root.iter():
            if _local(el.tag) == tag:
                try:
                    out.append([float(el.attrib["lon"]), float(el.attrib["lat"])])
                except (KeyError, ValueError):
                    pass
        return out

    coords = pts("trkpt") or pts("rtept") or pts("wpt")
    coords = [c for i, c in enumerate(coords) if i == 0 or c != coords[i - 1]]
    if len(coords) < 2:
        raise ValueError("GPX has fewer than 2 points")
    return name, coords


def slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40].strip("-") or "gpx"


def short_place(addr):
    town = addr.get("municipality") or addr.get("municipalitySubdivision") or addr.get("countrySecondarySubdivision")
    state = addr.get("countrySubdivision", "")
    state = STATE_ABBR.get(state, state)
    if not town:
        return None
    return town if state in ("TX", "") else f"{town}, {state}"


# ---------------------------------------------------------------- TomTom
def http_fetch(url: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "drive-mode-build/2.0",
                                                          **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")[:400]
        if e.code in (401, 403):
            raise KeyRejected(f"TomTom refused the key (HTTP {e.code}). Wrong key, key without the Routing API, "
                              f"or over the daily limit. TomTom said: {msg}") from None
        raise RuntimeError(f"HTTP {e.code}: {msg}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"network error: {e.reason}") from None


class KeyRejected(Exception):
    pass


def route(points, key, *, route_type, avoid=(), instructions=True, extra=None, supporting=None, fetch=http_fetch):
    locs = ":".join(f"{lat:.6f},{lng:.6f}" for lng, lat in points)
    params = [("key", key), ("routeType", route_type), ("traffic", "false"), ("travelMode", "car")]
    params += [("avoid", a) for a in avoid]
    if instructions:
        params += [("instructionsType", "text"), ("language", "en-US")]
    params += [("sectionType", "toll"), ("sectionType", "motorway"), ("sectionType", "urban"), ("sectionType", "speedLimit")]
    params += list((extra or {}).items())
    url = API.format(locs=urllib.parse.quote(locs, safe=":,")) + "?" + urllib.parse.urlencode(params)
    body = {"supportingPoints": [{"latitude": lat, "longitude": lng} for lng, lat in supporting]} if supporting else None
    data = fetch(url, body)
    if not data.get("routes"):
        raise RuntimeError(f"No route returned: {json.dumps(data)[:300]}")
    return data["routes"][0]


def _search_along(coords, query, category, key, fetch, log, what, limit=20):
    """TomTom Search Along Route for one POI category: raw results within ~5 min of the route, or None."""
    pts = thin(coords, 200)
    params = {"key": key, "maxDetourTime": FUEL_MAX_DETOUR_S, "limit": limit, "categorySet": category,
              "spreadingMode": "plan"}  # "auto" bunches results near the start
    url = ALONG.format(query=urllib.parse.quote(query)) + "?" + urllib.parse.urlencode(params)
    try:
        data = fetch(url, {"route": {"points": [{"lat": y, "lon": x} for x, y in pts]}})
    except Exception as e:  # a missing list must never cost us a built loop
        log(f"      {what} search failed ({str(e)[:80]})")
        return None
    return data.get("results", [])


def _on_route(results, coords):
    """(result, metres along the route) for results within ~5 min of it, in driving order."""
    grid = {}
    for p, d, _ in resample(coords, 50):
        grid.setdefault((int(p[0] / 0.01), int(p[1] / 0.01)), []).append((p, d))
    out = []
    for r in results:
        pos = r.get("position") or {}
        if "lat" not in pos or r.get("detourTime", 0) > FUEL_MAX_DETOUR_S:
            continue
        q = (pos["lon"], pos["lat"])
        cx, cy = int(q[0] / 0.01), int(q[1] / 0.01)
        near = [(haversine(q, p), d) for dx in range(-3, 4) for dy in range(-3, 4) for p, d in grid.get((cx + dx, cy + dy), ())]
        if near:  # up to ~3 km off the road: about a 5 min detour
            out.append((r, round(min(near)[1])))
    out.sort(key=lambda x: x[1])
    return out


def _town(r):
    addr = r.get("address") or {}
    return addr.get("municipality") or addr.get("municipalitySubdivision") or ""


def fuel_along(coords, key, fetch=http_fetch, log=print):
    """Gas stations within ~5 min of the route, in driving order: [{name, town, atM, detourS}].
    None if the search failed (so the app says nothing rather than 'no gas').
    Asks about the route in two open halves (2 requests): sent whole, a loop that ends where it starts
    came back with almost no stations, and 20 results is thin for a long drive."""
    total = line_length(coords)
    results = []
    for a, z in FUEL_PIECES:
        got = _search_along(segment(coords, total * a, total * z) or coords, "petrol station", FUEL_CATEGORY,
                            key, fetch, log, "gas station")
        if got is None:
            return None
        results += got
        time.sleep(0.3)
    out, seen = [], set()
    for r, at in _on_route(results, coords):
        pos = r["position"]
        k = (round(pos["lat"], 4), round(pos["lon"], 4))
        if k in seen:  # found by both halves
            continue
        seen.add(k)
        out.append({"name": ((r.get("poi") or {}).get("name") or "Gas station")[:40], "town": _town(r),
                    "atM": at, "detourS": round(r.get("detourTime", 0))})
    return out


# ---------------------------------------------------------------- pit stops: last gas, food about halfway
FOOD_CATEGORY = 7315          # TomTom POI category: restaurant
FOOD_MIN_ROUTE_S = 60 * 60    # only drives of an hour or more get a food stop (and the lookup)
FOOD_SEARCH = (0.2, 0.8)      # ask TomTom only about this part of the drive...
FOOD_WINDOW = (0.3, 0.7)      # ...and pick from this part: "about halfway"
GAS_GAP_M = 40 * 1609.344     # a stretch this long without gas...
GAS_GAP_S = 45 * 60           # ...or this long in time earns a "last gas" stop
FAST_FOOD = re.compile(r"fast food|doughnut|donut|ice cream|coffee|snack|bakery|dessert", re.I)
CHAIN_NAME = re.compile(r"mcdonald|sonic|subway|dairy queen|burger king|wendy'?s|taco bell|whataburger|chick-fil|braum|"
                        r"pizza hut|domino|papa john|kfc|popeyes|arby|jack in the box|little caesar|church'?s chicken|"
                        r"starbucks|denny|ihop|applebee|chili'?s|cracker barrel|waffle house|golden corral|panda express|"
                        r"chipotle|jimmy john|jersey mike|schlotzsky|carl'?s jr|hardee|long john|"
                        r"golden chick|taco bueno|taco casa|pizza inn|mazzio|del taco|olive garden|outback|"
                        r"texas roadhouse|buffalo wild|cicis|wingstop|raising cane|freddy|culver|zaxby|"
                        r"allsup|love'?s travel|pilot travel|flying j|buc-ee|7-eleven|circle k|stripes|valero|shell|exxon|chevron", re.I)


def food_tier(r):
    """0 a local sit-down place, 1 a chain, 2 fast food or a gas-station counter."""
    poi = r.get("poi") or {}
    cats = " ".join([*(poi.get("categories") or []),
                     *(n.get("name", "") for c in poi.get("classifications") or [] for n in c.get("names") or [])])
    if FAST_FOOD.search(cats) or any(c.get("id") == 7315015 for c in poi.get("categorySet") or []):
        return 2
    if poi.get("brands") or CHAIN_NAME.search(poi.get("name", "")):
        return 1
    return 0


def food_along(coords, time_s, key, fetch=http_fetch, log=print):
    """Places to eat within ~5 min of the middle part of the route: [{name, town, atM, detourS, tier}].
    [] for drives under an hour (no request), None if the search failed."""
    if time_s < FOOD_MIN_ROUTE_S:
        return []
    total = line_length(coords)
    mid = segment(coords, total * FOOD_SEARCH[0], total * FOOD_SEARCH[1])
    results = _search_along(mid, "restaurant", FOOD_CATEGORY, key, fetch, log, "food")
    if results is None:
        return None
    out = []
    for r, at in _on_route(results, coords):
        name = (r.get("poi") or {}).get("name")
        if name:
            out.append({"name": name[:40], "town": _town(r), "atM": at,
                        "detourS": round(r.get("detourTime", 0)), "tier": food_tier(r)})
    return out


def pit_stops(route_doc):
    """At most two stops worth telling a driver about, in driving order:
    the last gas before the longest stretch without any (if it's over GAS_GAP_M or GAS_GAP_S),
    and one food stop about halfway (local places first, then closest to halfway, then least detour)."""
    total = route_doc.get("lengthM") or line_length(route_doc["coords"])
    per_m = (route_doc.get("timeS") or total / 15) / total if total else 0
    out = []
    fuel = sorted(route_doc.get("fuel") or [], key=lambda f: f["atM"])
    best = None
    for i, f in enumerate(fuel):
        gap = (fuel[i + 1]["atM"] if i + 1 < len(fuel) else total) - f["atM"]
        if (gap >= GAS_GAP_M or gap * per_m >= GAS_GAP_S) and (best is None or gap > best[0]):
            best = (gap, f)
    if best:
        gap, f = best
        out.append({"kind": "gas", "name": f["name"], "town": f.get("town", ""), "atM": f["atM"],
                    "detourS": f.get("detourS", 0), "gapM": round(gap), "gapS": round(gap * per_m)})
    lo, hi = total * FOOD_WINDOW[0], total * FOOD_WINDOW[1]
    food = [f for f in route_doc.get("food") or [] if lo <= f["atM"] <= hi]
    if food:
        f = min(food, key=lambda f: (f.get("tier", 0), round(abs(f["atM"] / total - 0.5) * 10), f.get("detourS", 0)))
        out.append({"kind": "food", "name": f["name"], "town": f.get("town", ""), "atM": f["atM"],
                    "detourS": f.get("detourS", 0)})
    return sorted(out, key=lambda p: p["atM"])


def reverse_geocode(p, key, fetch=http_fetch):
    url = REVGEO.format(lat=p[1], lng=p[0]) + "?" + urllib.parse.urlencode({"key": key, "radius": 5000})
    try:
        data = fetch(url, None)
        return short_place(data["addresses"][0]["address"])
    except Exception:
        return None


def parse_route(r):
    """TomTom route -> (coords, instructions, lengthM, timeS, sections)."""
    coords = []
    for leg in r.get("legs", []):
        pts = [[p["longitude"], p["latitude"]] for p in leg.get("points", [])]
        if coords and pts and pts[0] == coords[-1]:
            pts = pts[1:]
        coords.extend(pts)
    coords = [[round(x, 5), round(y, 5)] for x, y in coords]

    instr = []
    for ins in (r.get("guidance") or {}).get("instructions", []):
        if ins.get("instructionType") in SKIP_TYPES or ins.get("maneuver") in SKIP_MANEUVERS:
            continue
        msg = ins.get("message") or ins.get("combinedMessage")
        if not msg:
            continue
        item = {"d": round(ins.get("routeOffsetInMeters", 0)), "msg": msg, "maneuver": ins.get("maneuver", "")}
        if ins.get("street"):
            item["street"] = ins["street"]
        if ins.get("roadNumbers"):
            item["roads"] = ins["roadNumbers"]
        instr.append(item)
    s = r["summary"]
    return coords, instr, s["lengthInMeters"], s["travelTimeInSeconds"], r.get("sections", [])


def speed_limits(sections, coords):
    """Posted limits along the route as [[startM, endM, mph], ...], neighbours with the same limit merged.
    US limits are posted in 5 mph steps, so TomTom's km/h (105 = 65 mph) rounds cleanly."""
    from itertools import accumulate
    cum = [0.0, *accumulate(haversine(a, b) for a, b in zip(coords, coords[1:]))]
    out = []
    for s in sorted((s for s in sections if s.get("sectionType") == "SPEED_LIMIT" and s.get("maxSpeedLimitInKmh")),
                    key=lambda s: s.get("startPointIndex", 0)):
        i, j = s.get("startPointIndex", 0), min(s.get("endPointIndex", 0), len(cum) - 1)
        if j <= i:
            continue
        mph = int(round(s["maxSpeedLimitInKmh"] / 1.609344 / 5) * 5)
        a, b = round(cum[min(i, j)]), round(cum[j])
        if out and out[-1][2] == mph and a - out[-1][1] < 30:
            out[-1][1] = b
        else:
            out.append([a, b, mph])
    return out


def section_warnings(sections, coords):
    """Km of toll road / motorway in a route (requested with sectionType)."""
    from itertools import accumulate
    cum = [0.0, *accumulate(haversine(a, b) for a, b in zip(coords, coords[1:]))]
    km = {}
    for s in sections:
        kind = s.get("sectionType")
        kind = "TOLL_ROAD" if kind == "TOLL" else kind
        if kind in ("TOLL_ROAD", "MOTORWAY") and "startPointIndex" in s and "endPointIndex" in s:
            i, j = s["startPointIndex"], min(s["endPointIndex"], len(cum) - 1)
            km[kind] = km.get(kind, 0) + max(0.0, cum[j] - cum[min(i, j)]) / 1000
    names = {"TOLL_ROAD": "toll road", "MOTORWAY": "highway"}
    return [f"uses ~{v:.1f} km of {names[k]}" for k, v in km.items() if v >= 0.2]


def roads_driven(instructions, limit=8):
    seen, out = set(), []
    for ins in instructions:
        names = ins.get("roads") or ([ins["street"]] if ins.get("street") else [])
        for n in names[:1]:
            if n and n not in seen:
                seen.add(n)
                out.append(n)
    return out[:limit]


def finish_instructions(instr, is_loop, stretch=False):
    if instr and instr[-1]["maneuver"].startswith("ARRIVE"):
        instr[-1]["msg"] = ("Loop complete. You're back at the start." if is_loop
                            else "End of the stretch." if stretch else "Route complete. You've arrived.")
    return instr


# ---------------------------------------------------------------- importing
def import_inbox(doc, key=None, fetch=http_fetch, log=print):
    """Turn every gpx-inbox/*.gpx into a loop record. Returns the new loop ids."""
    if not INBOX.exists():
        return []
    new_ids = []
    taken = {l["id"] for l in doc["loops"]}
    for f in sorted(INBOX.glob("*.gpx")):
        try:
            name, coords = parse_gpx(f.read_text(encoding="utf-8", errors="replace"))
        except (ET.ParseError, ValueError) as e:
            log(f"  ! skipped {f.name}: {e}")
            continue
        name = name or f.stem.replace("_", " ").replace("-", " ").strip().title()
        base = "loop-" + slugify(name)
        lid, n = base, 2
        while lid in taken:
            lid, n = f"{base}-{n}", n + 1
        taken.add(lid)
        is_loop = haversine(coords[0], coords[-1]) < 500
        start = [round(coords[0][0], 5), round(coords[0][1], 5)]
        start_name = (reverse_geocode(start, key, fetch) if key else None) or f"{start[1]:.4f}, {start[0]:.4f}"
        length = line_length(coords)
        via = [[round(x, 5), round(y, 5)] for x, y in every(coords, length / 5)][:4]  # for the town-name fallback link
        GPX_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), GPX_DIR / f"{lid}.gpx")
        doc["loops"].append({
            "id": lid, "order": max([l.get("order", 0) for l in doc["loops"]] + [0]) + 1,
            "name": name, "startName": start_name, "start": start, "via": via,
            "approachMin": None, "loopMin": round(length / 1609.344 / 40 * 60), "loopMi": round(length / 1609.344),
            "blurb": "", "routeBuilt": False, "source": "gpx", "gpx": f"data/gpx/{lid}.gpx", "isLoop": is_loop,
        })
        new_ids.append(lid)
        log(f"  + imported {f.name} as {lid} ({name}, starts in {start_name}, {'loop' if is_loop else 'one way'})")
    return new_ids


def build_key(loop):
    """Changes whenever a loop's definition (or its GPX file) changes, so --pending knows to rebuild."""
    h = hashlib.sha1()
    parts = [BUILD_VERSION, loop["start"], loop["via"], loop.get("gpx"), loop.get("end"),
             loop.get("keepOutAndBack"), loop.get("cutOutAndBack")]
    if loop.get("routeType"):  # only when set, so existing drives keep their keys
        parts.append(loop["routeType"])
    if loop.get("allowMotorways"):
        parts.append("allowMotorways")
    if loop.get("allowRepeats"):
        parts.append("allowRepeats")
    h.update(json.dumps(parts, sort_keys=True).encode())
    if loop.get("gpx") and (ROOT / loop["gpx"]).exists():
        h.update((ROOT / loop["gpx"]).read_bytes())
    return h.hexdigest()[:12]


# ---------------------------------------------------------------- building
def repeated_m(coords, via):
    return sum(s["lengthM"] for s in find_spurs(coords, via))


_scenery_cache: list[tuple[list, str | None]] = []


def _scenery_query(p):
    lng, lat = p
    a = f"around:{SCENERY_RADIUS_M},{lat:.6f},{lng:.6f}"
    return (f'[out:json][timeout:25];is_in({lat:.6f},{lng:.6f})->.in;('
            f'area.in[boundary~"^(protected_area|national_park)$"][name];'
            f'area.in[leisure~"^(park|nature_reserve)$"][name];'
            f'nwr({a})[boundary~"^(protected_area|national_park)$"][name];'
            f'nwr({a})[natural=water][name];nwr({a})[water~"^(lake|reservoir|river)$"][name];'
            f'nwr({a})[waterway~"^(river|dam)$"][name];'
            f'nwr({a})[tourism~"^(viewpoint|attraction|picnic_site|camp_site)$"];'
            f'nwr({a})[natural~"^(beach|peak|cliff)$"];'
            f'nwr({a})[leisure~"^(park|nature_reserve|beach_resort|slipway|marina)$"][name];'
            f');out tags 12;')


def _scenic_name(elements):
    """The most worthwhile named place among OpenStreetMap results, or '' if there's nothing."""
    def rank(t):
        if t.get("boundary") in ("protected_area", "national_park") or t.get("leisure") == "nature_reserve":
            return 0
        if t.get("natural") == "water" or t.get("water") or t.get("waterway"):
            return 1
        if t.get("tourism") == "viewpoint" or t.get("natural") in ("beach", "peak", "cliff"):
            return 2
        return 3
    found = sorted((rank(e.get("tags", {})), i, e.get("tags", {})) for i, e in enumerate(elements))
    for _, _, t in found:
        if t.get("name"):
            return t["name"]
    generic = {"viewpoint": "a viewpoint", "camp_site": "a campground", "picnic_site": "a picnic area",
               "beach": "a beach", "peak": "a peak", "cliff": "a cliff"}
    for _, _, t in found:
        for v in (t.get("tourism"), t.get("natural")):
            if v in generic:
                return generic[v]
    return ""


def scenery(p, fetch=http_fetch, log=print):
    """Something worth driving to near p (a lake, park, viewpoint...): its name, '' if nothing, or None if
    OpenStreetMap couldn't be asked. Remembers answers within 300 m for the rest of the run."""
    for q, name in _scenery_cache:
        if haversine(p, q) < 300:
            return name
    url = "?" + urllib.parse.urlencode({"data": _scenery_query(p)})
    err = None
    for base in OVERPASS:
        try:
            data = fetch(base + url)
        except (RuntimeError, KeyRejected, ValueError) as e:  # ValueError: an HTML error page instead of JSON
            err = e
            continue
        if not isinstance(data, dict) or "elements" not in data:
            err = "no data"
            continue
        name = _scenic_name(data["elements"])
        _scenery_cache.append((list(p), name))
        return name
    log(f"      couldn't check the scenery ({str(err)[:80]}); judging by curves only")
    _scenery_cache.append((list(p), None))
    return None


# ---------------------------------------------------------------- stops along the way
# "Interesting stops": named parks and protected areas, lakes, viewpoints and marinas near the road.
# They add a little to a road's appeal; the drive itself (curves) stays what counts.
STOPS_RADIUS_M = 500     # a built route lists stops this close to it
STOPS_MAX = 5            # ...at most this many on the drive card
STOP_RANK = {"park": 0, "lake": 1, "viewpoint": 2, "marina": 3}
STOP_GENERIC = {"viewpoint": "a viewpoint", "marina": "a marina"}
# A leisure=park counts only when it's more than a town park: state, national, wildlife, a lake park...
STOP_PARK_NAME = re.compile(r"\b(state|national|wildlife|nature|preserve|recreation|regional|county|lake|"
                            r"wilderness|grassland|forest|canyon|falls|scenic|public use area)\b", re.I)
# Placeholder names, and the NRCS flood-control stock ponds ("Soil Conservation Service Site 17 Reservoir")
STOP_JUNK_NAME = re.compile(r"noname|unnamed|^(lake|pond|reservoir)$|soil con[a-z]*vation|\bsite\s*(number\s*|no\.?\s*)?\d", re.I)
STOP_LAKE_NAME = re.compile(r"\b(lake|reservoir)\b", re.I)
STOP_MIN_SIZE_M = {"park": 300, "lake": 500}  # across (bounding-box diagonal): skips pocket parks and ponds
STOP_TAG_FILTERS = ('[boundary~"^(protected_area|national_park)$"][name]', '[leisure~"^(park|nature_reserve)$"][name]',
                    '[natural=water][name]', '[tourism=viewpoint]', '[leisure=marina]')


def stop_kind(tags):
    """'park', 'lake', 'viewpoint' or 'marina' when an OpenStreetMap feature is worth a stop, else None."""
    name = tags.get("name", "")
    if STOP_JUNK_NAME.search(name):
        name = ""
    if tags.get("tourism") == "viewpoint":
        return "viewpoint"
    if tags.get("leisure") == "marina":
        return "marina"
    if name and (tags.get("boundary") in ("protected_area", "national_park") or tags.get("leisure") == "nature_reserve"):
        return "park"
    if name and tags.get("leisure") == "park" and STOP_PARK_NAME.search(name):
        return "park"
    if name and tags.get("natural") == "water":
        w = tags.get("water")
        if w in ("lake", "reservoir") or (w is None and STOP_LAKE_NAME.search(name)):
            return "lake"
    return None


def stop_label(kind, tags):
    name = tags.get("name", "")
    if not name or STOP_JUNK_NAME.search(name):
        return STOP_GENERIC.get(kind, "")
    if kind == "park":  # "Ray Roberts Lake State Park - Elm Fork Unit": one park, however many units
        name = name.split(" - ")[0].strip()
    return name


def stop_big_enough(kind, bb):
    """bb = (west, south, east, north) or None (a node: always big enough)."""
    need = STOP_MIN_SIZE_M.get(kind)
    return not need or bb is None or haversine(bb[:2], bb[2:]) >= need


def _stops_query(coords):
    """Overpass query for stops within STOPS_RADIUS_M of the line, plus parks the line runs inside."""
    length = line_length(coords)
    line = thin(coords, max(400.0, length / 100))  # keeps the URL short (~100 points)
    poly = ",".join(f"{lat:.4f},{lng:.4f}" for lng, lat in line)
    m = 0.01  # ~1 km round the route's box
    bb = (f"({min(p[1] for p in coords) - m:.4f},{min(p[0] for p in coords) - m:.4f},"
          f"{max(p[1] for p in coords) + m:.4f},{max(p[0] for p in coords) + m:.4f})")
    inside = "".join(f"is_in({lat:.4f},{lng:.4f});" for lng, lat in thin(coords, max(5000.0, length / 15)))
    return (f'[out:json][timeout:90];({inside})->.in;'
            f'(area.in[boundary~"^(protected_area|national_park)$"][name];area.in[leisure~"^(park|nature_reserve)$"][name];)->.pa;'
            f'(' + "".join(f"nwr{f}{bb};" for f in STOP_TAG_FILTERS) + ')->.cand;'
            f'(way(pivot.pa);rel(pivot.pa);nwr.cand(around:{STOPS_RADIUS_M},{poly}););out tags bb;')


def pick_stops(elements, coords, limit=STOPS_MAX):
    """Overpass elements -> up to `limit` stop names, best kinds first, listed in the order you reach them."""
    if not coords:
        return []
    grid_pts = thin(coords, 200.0)
    along = [0.0]
    for a, b in zip(grid_pts, grid_pts[1:]):
        along.append(along[-1] + haversine(a, b))
    found = {}
    for el in elements:
        t = el.get("tags", {})
        kind = stop_kind(t)
        if not kind:
            continue
        b = el.get("bounds")
        bb = (b["minlon"], b["minlat"], b["maxlon"], b["maxlat"]) if b else None
        if not stop_big_enough(kind, bb):
            continue
        at = [el["lon"], el["lat"]] if "lon" in el else [(bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2] if bb else None
        name = stop_label(kind, t)
        k = name.lower()
        m = min(range(len(grid_pts)), key=lambda i: haversine(grid_pts[i], at)) if at else 0
        cand = (STOP_RANK[kind], along[m], name)
        if k not in found or cand < found[k]:
            found[k] = cand
    best = sorted(found.values())[:limit]
    return [name for _, _, name in sorted(best, key=lambda c: c[1])]


def stops_along(coords, fetch=http_fetch, log=print, retry_s=20):
    """Named stops along a route (see pick_stops), or None if OpenStreetMap couldn't be asked
    (each mirror is tried twice, retry_s apart: the free servers are often briefly too busy)."""
    url = "?" + urllib.parse.urlencode({"data": _stops_query(coords)})
    err = None
    for base in OVERPASS + ("",) + OVERPASS:
        if not base:
            if err == "no data":  # an answer, just not Overpass's: asking again won't help
                break
            time.sleep(retry_s)
            continue
        try:
            data = fetch(base + url)
        except (RuntimeError, KeyRejected, ValueError) as e:
            err = e
            continue
        if not isinstance(data, dict) or "elements" not in data:
            err = "no data"
            continue
        return pick_stops(data["elements"], coords)
    log(f"      couldn't look up stops along the way ({str(err)[:80]})")
    return None


def point_along(coords, m):
    """The point m metres along the line."""
    if m <= 0:
        return list(coords[0])
    run = 0.0
    for a, b in zip(coords, coords[1:]):
        seg = haversine(a, b)
        if seg and run + seg >= m:
            t = (m - run) / seg
            return [round(a[0] + (b[0] - a[0]) * t, 6), round(a[1] + (b[1] - a[1]) * t, 6)]
        run += seg
    return list(coords[-1])


def jogs(coords, step=25.0, near_m=JOG_GAP_M, detour=JOG_DETOUR_M, ratio=4.0):
    """Where the route leaves a road, loops round a block or two and rejoins it heading the same way
    (a pin just off the road, or the router finding a "thrilling" side street). Each is (leftM, backM):
    the outermost such detour, where the way back is at least `ratio` times the shortcut."""
    s = resample(coords, step)
    cell = 0.002
    grid = {}
    for i, (p, _, _) in enumerate(s):
        grid.setdefault((int(p[0] / cell), int(p[1] / cell)), []).append(i)
    found = []
    for p, d, h in s:
        cx, cy, best = int(p[0] / cell), int(p[1] / cell), None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((cx + dx, cy + dy), ()):
                    q, dj, hj = s[j]
                    r = dj - d
                    if not detour[0] <= r <= detour[1] or (best and r <= best[1] - best[0]):
                        continue
                    g = haversine(p, q)
                    if g <= near_m and r >= ratio * max(g, 1) and abs((h - hj + 180) % 360 - 180) <= 60:
                        best = (d, dj)
        if best:
            found.append(best)
    out = []
    for a, z in sorted(found):
        if out and a <= out[-1][1]:
            if z - a > out[-1][1] - out[-1][0]:
                out[-1] = (a, z)
            continue
        out.append((a, z))
    return out


def uturns(coords, instr):
    """Where the route turns around or jogs off its road: TomTom's own U-turn steps, any out-and-back the
    line shows, and any detour round a block that comes back to the same road (see jogs).
    Each is {"mouthM": where it leaves the road, "tipM": its far end, "backM": where it's back}."""
    found = []
    for s in find_spurs(coords, (), near_m=35.0, min_gap_m=200.0, min_len_m=50.0):  # 35 m: both sides of a divided road
        found.append({"mouthM": s["atM"], "tipM": s["tipM"], "backM": s["backM"], "endM": s["endM"]})
    for ins in instr:
        if ins.get("maneuver") in UTURN_MANEUVERS and not any(abs(u["tipM"] - ins["d"]) < 400 for u in found):
            found.append({"mouthM": max(0, ins["d"] - 100), "tipM": ins["d"], "backM": ins["d"] + 100})
    turns = list(found)
    for a, z in jogs(coords):
        if not any(a - 100 <= u["tipM"] <= z + 100 for u in turns):  # an out-and-back also rejoins its road: count it once
            found.append({"mouthM": a, "tipM": (a + z) / 2, "backM": z, "jog": True})
    return sorted(found, key=lambda u: u["tipM"])


def _stop_offsets(coords, pts):
    """Roughly how far along the route each stop is, searching forward so a loop that passes a stop
    twice picks the pass in order."""
    s = resample(coords, 25.0)
    out, i = [0.0], 0
    for p in pts[1:-1]:
        j = min(range(i, len(s)), key=lambda j: haversine(p, s[j][0]), default=i)
        out.append(s[j][1] if s else 0.0)
        i = j
    out.append(s[-1][1] if s else 0.0)
    return out


def _jog_pins(pts, parsed):
    """Pins that keep the route on its road past jogs no stop explains: [(insert at index, point)].
    The pin goes midway between where the route leaves the road and where it's back, which is on
    the road itself. Curvy detours are left alone; they may be the good bit."""
    coords, instr, total = parsed[0], parsed[1], parsed[2]
    offs, out = None, []
    for u in uturns(coords, instr):
        if not u.get("jog") or _blame(u, coords, pts, total) is not None:
            continue
        if twisty_score(segment(coords, u["mouthM"], u["backM"])) >= UTURN_KEEP_CURVES:
            continue
        a, z = point_along(coords, u["mouthM"]), point_along(coords, u["backM"])
        offs = offs or _stop_offsets(coords, pts)
        at = max(1, min(len(pts) - 1, sum(o <= u["mouthM"] for o in offs[:-1])))
        out.append((at, [round((a[0] + z[0]) / 2, 6), round((a[1] + z[1]) / 2, 6)]))
    return out


def _blame(u, coords, pts, total):
    """Which stop (index into pts) made the route turn around, or None."""
    tip = point_along(coords, u["tipM"])
    k, d = min(((k, haversine(tip, p)) for k, p in enumerate(pts[:-1])), key=lambda kd: kd[1])
    if d > UTURN_NEAR_M:
        return None
    if k == 0:  # the start/finish only counts at the very beginning or end, not when the loop passes by it
        if u["tipM"] < 2 * UTURN_NEAR_M:
            return 0
        if total - u["tipM"] < 2 * UTURN_NEAR_M:
            return len(pts) - 1
        return None
    return k


def _uturn_score(parsed, via):
    return (len(uturns(parsed[0], parsed[1])), repeated_m(parsed[0], via))


def segment(coords, a, z):
    """The part of the line from a to z metres along it."""
    out, run = [], 0.0
    for p, q in zip(coords, coords[1:]):
        if a <= run <= z:
            out.append(p)
        run += haversine(p, q)
    return out


def _uturn_moves(pts, parsed, keep=(), cut=(), scenic=None):
    """Which stops to move: {index: new point}, and which out-and-backs to keep: {index: why}.
    Several turnarounds at one stop (a pin on a side street off a divided road, say) count as one, from
    the junction where the route first left its way. Via numbers in keep/cut (from loops.json) win."""
    coords, instr, total = parsed[0], parsed[1], parsed[2]
    by_stop = {}
    for u in uturns(coords, instr):
        k = _blame(u, coords, pts, total)
        if k is None:
            continue
        g = by_stop.setdefault(k, dict(u))
        g["mouthM"], g["tipM"], g["backM"] = min(g["mouthM"], u["mouthM"]), max(g["tipM"], u["tipM"]), max(g["backM"], u["backM"])
    moves, kept = {}, {}
    for k, u in sorted(by_stop.items()):
        if k == 0:
            # Left the start the wrong way: start where you're back past it, facing the right way. Or the
            # start and finish share a stretch (the way back comes at the very end): start where it ends.
            stem = u["backM"] > total - 2 * UTURN_NEAR_M and "endM" in u
            back = point_along(coords, (u["endM"] if stem else u["backM"]) + UTURN_BACKOFF_M)
            if haversine(pts[0], back) <= UTURN_ENDS_MAX_M:
                moves[0] = back
            continue
        mouth = point_along(coords, u["mouthM"] - UTURN_BACKOFF_M)
        far = haversine(pts[k], mouth)
        if k == len(pts) - 1:  # finish: stop at the junction instead of driving past and turning back
            if far <= UTURN_ENDS_MAX_M:
                moves[k] = mouth
            continue
        if k in cut:
            moves[k] = mouth
        elif k in keep:
            kept[k] = "you asked to keep it"
        elif far <= UTURN_MOVE_MAX_M:
            moves[k] = mouth  # just a badly placed pin
        elif twisty_score(segment(coords, u["mouthM"], u["tipM"])) >= UTURN_KEEP_CURVES:
            kept[k] = "curvy road"
        else:
            place = scenic(point_along(coords, u["tipM"])) if scenic else None
            if place:
                kept[k] = f"leads to {place}"
            else:
                moves[k] = mouth  # a straight road to nowhere in particular: turn at the junction instead
    return moves, kept


def avoid_uturns(pts, parsed, ask, log=print, keep=(), cut=(), scenic=None):
    """The no U-turn rule. A stop on a side street or dead end makes the route drive in, turn around and
    come back. Move that stop back to the junction where the route left its way, and route again.
    Longer out-and-backs stay when the road is curvy (you can always drive further down it) and are cut
    back to the junction when it's a straight stretch, unless it leads somewhere worth seeing (a lake, a park,
    a viewpoint). keep/cut are via numbers from loops.json that override all that.
    A change is kept only when it has fewer U-turns."""
    pts = [list(p) for p in pts]
    orig = list(range(len(pts)))  # loops.json via number of each stop; None for pins this rule adds
    now = lambda nums: {i for i, o in enumerate(orig) if o in nums}
    best, best_score = parsed, _uturn_score(parsed, pts[1:-1])
    tried = set()
    for _ in range(NO_UTURN_ROUNDS):
        moves, kept = _uturn_moves(pts, best, now(keep), now(cut), scenic)
        moves = {k: v for k, v in moves.items() if (k, tuple(v)) not in tried}
        pins = [(k, v) for k, v in _jog_pins(pts, best) if ("pin", tuple(v)) not in tried]
        if not moves and not pins:
            break
        tried |= {(k, tuple(v)) for k, v in moves.items()} | {("pin", tuple(v)) for _, v in pins}
        trial, trial_orig = [moves.get(k, p) for k, p in enumerate(pts)], list(orig)
        for k, v in sorted(pins, key=lambda kv: -kv[0]):  # from the back, so earlier indexes stay put
            trial.insert(k, v)
            trial_orig.insert(k, None)
        try:
            cand = parse_route(ask(trial))
        except RuntimeError as e:
            log(f"      U-turn fix not available ({str(e)[:80]})")
            break
        score = _uturn_score(cand, trial[1:-1])
        if score[0] < best_score[0] and cand[3] >= LOOP_MIN * 60:
            what = ", ".join(x for x in (moves and f"moved {len(moves)} stop(s)", pins and f"pinned {len(pins)} jog(s) to the road") if x)
            log(f"      U-turns/jogs {best_score[0]} -> {score[0]} ({best[3] // 60} -> {cand[3] // 60} min, {what})")
            best, best_score, pts, orig = cand, score, trial, trial_orig
        else:
            break
    _, kept = _uturn_moves(pts, best, now(keep), now(cut), scenic)
    for k, why in sorted(kept.items()):
        log(f"      kept the out-and-back at via #{orig[k] if orig[k] is not None else '(added)'}: {why}")
    if best_score[0] > len(kept):
        log(f"      still turns around or jogs off the road {best_score[0]} time(s)")
    return best


def build_waypoint_loop(loop, key, extra, fetch, log=print):
    """Ask TomTom twice: as-is, and told not to reuse roads. A loop that doesn't drive the same road
    out and back is nicer, but only if it doesn't send you on a long detour to get there.
    Then apply the no U-turn rule to whichever won."""
    pts = [loop["start"], *loop["via"], loop.get("end", loop["start"])]
    avoid = ["tollRoads"] if loop.get("allowMotorways") else ["tollRoads", "motorways"]  # a day trip may hop an interstate between its roads
    kind, extra = route_kind(loop, extra)
    plain = parse_route(route(pts, key, route_type=kind, avoid=avoid, extra=extra, fetch=fetch))
    chosen, use = plain, avoid
    fresh = None
    if not is_stretch(loop) and not loop.get("allowRepeats"):  # a stretch is one road end to end: nothing to reuse
        time.sleep(0.3)
        try:
            fresh = parse_route(route(pts, key, route_type=kind, avoid=[*avoid, "alreadyUsedRoads"], extra=extra, fetch=fetch))
        except RuntimeError as e:
            log(f"      no-repeat route not available ({str(e)[:80]})")
    if fresh:
        rp, rf = repeated_m(plain[0], loop["via"]), repeated_m(fresh[0], loop["via"])
        if rf < rp and fresh[3] <= plain[3] * NO_REPEAT_MAX_SLOWER:
            log(f"      fewer repeated roads ({rp / 1000:.1f} -> {rf / 1000:.1f} km, {plain[3] // 60} -> {fresh[3] // 60} min)")
            chosen, use = fresh, [*avoid, "alreadyUsedRoads"]
        elif rf < rp:
            log(f"      kept the route with repeats: avoiding them takes {fresh[3] // 60} min instead of {plain[3] // 60}")

    def ask(points):
        time.sleep(0.3)
        return route(points, key, route_type=kind, avoid=use, extra=extra, fetch=fetch)
    keep, cut = out_and_back_choices(loop, log)
    return avoid_uturns(pts, chosen, ask, log, keep, cut, lambda p: scenery(p, fetch, log)), None


ROUTE_TYPES = ("thrilling", "fastest")


def route_kind(loop, extra):
    """TomTom route type for a waypoint drive: "thrilling" unless loops.json says "routeType": "fastest".
    Fastest suits a long day trip whose curvy roads are pinned by via points: across flat country between
    them, thrilling zigzags over section-line county roads. Windingness and hilliness only go with thrilling."""
    kind = loop.get("routeType", "thrilling")
    if kind not in ROUTE_TYPES:
        raise ValueError(f"{loop['id']}: routeType must be one of {', '.join(ROUTE_TYPES)}, not {kind!r}")
    if kind != "thrilling":
        extra = {k: v for k, v in (extra or {}).items() if k not in ("windingness", "hilliness")}
    return kind, extra


def out_and_back_choices(loop, log=print):
    """Via numbers (1 = first via point) from the loop's keepOutAndBack / cutOutAndBack lists."""
    n = len(loop.get("via", []))
    out = []
    for field in ("keepOutAndBack", "cutOutAndBack"):
        vals = loop.get(field) or []
        good = {v for v in vals if isinstance(v, int) and 1 <= v <= n}
        if len(good) != len(vals):
            log(f"      {field}: ignoring {[v for v in vals if v not in good]} (via points are numbered 1 to {n})")
        out.append(good)
    keep, cut = out
    return keep - cut, cut


def build_gpx_loop(loop, key, fetch, log=print):
    """Follow the GPX line: try TomTom route reconstruction, then dense via points; keep the closest match."""
    _, gpx = parse_gpx((ROOT / loop["gpx"]).read_text(encoding="utf-8", errors="replace"))
    gpx = thin(gpx, 15)
    origin, dest = gpx[0], gpx[-1]
    if haversine(origin, dest) < 30:  # closed loop: end ~100 m short of the start so the route isn't zero-length
        total = line_length(gpx)
        cut, run = [gpx[0]], 0.0
        for a, b in zip(gpx, gpx[1:]):
            run += haversine(a, b)
            if run > total - 100:
                break
            cut.append(b)
        gpx = cut
        dest = gpx[-1]
    attempts = []

    try:  # 1) reconstruction from supporting points (they must start and end at origin/dest)
        support = thin(gpx, 60)
        r = route([origin, dest], key, route_type="fastest", supporting=support, fetch=fetch)
        parsed = parse_route(r)
        attempts.append((fidelity(gpx, parsed[0]), "reconstruction", parsed))
    except RuntimeError as e:
        log(f"      reconstruction not accepted ({str(e)[:80]}), using via points")

    for spacing in (3000, 1000):  # 2) via points along the GPX line
        if attempts and max(a[0] for a in attempts) >= FIDELITY_OK:
            break
        vias = every(gpx, spacing)[:140]
        time.sleep(0.3)
        r = route([origin, *vias, dest], key, route_type="fastest", fetch=fetch)
        parsed = parse_route(r)
        attempts.append((fidelity(gpx, parsed[0]), f"via points every {spacing // 1000} km", parsed))

    score, how, parsed = max(attempts, key=lambda a: a[0])
    log(f"      follows the GPX {score:.0%} ({how})")
    return parsed, score


def build_one(loop, key, home, extra, fetch=http_fetch, log=print):
    if is_stretch(loop):
        return build_stretch(loop, key, home, extra, fetch, log)
    return _build_route(loop, key, home, extra, fetch, log)


def build_stretch(loop, key, home, extra, fetch=http_fetch, log=print):
    """Both directions (each gets its own turns and its own U-turn fixes), then the stretch bar."""
    rd, warn = _build_route(loop, key, home, extra, fetch, log)
    log("      the other way:")
    back = reversed_stretch(loop)
    time.sleep(0.3)
    rd_back, warn_back = _build_route(back, key, None, extra, fetch, log)
    rd_back["id"] = f"{loop['id']}-rev"
    rd["reverse"] = rd_back  # main() writes it to <id>-rev.json
    warn += [f"other way: {w}" for w in warn_back if w not in warn]
    for k in ("twisty", "curvyMi"):
        loop[k] = min(loop[k], back.get(k, loop[k]))  # rate it by its less curvy direction
    if "curvesKey" not in back:
        loop.pop("curvesKey", None)
    loop["backMin"] = back["loopMin"]
    if home:
        time.sleep(0.3)
        try:
            loop["approachEndMin"] = approach_min(home, loop["end"], key, fetch)
        except RuntimeError as e:
            warn.append(f"couldn't time the drive from home to the far end ({str(e)[:120]})")
    warn += stretch_verdict(loop)
    return rd, warn


def approach_min(home, point, key, fetch=http_fetch):
    """Minutes from home to a point, the fastest way (toll roads allowed: see APPROACH_AVOID)."""
    a = route([home, point], key, route_type="fastest", avoid=APPROACH_AVOID, instructions=False, fetch=fetch)
    return round(a["summary"]["travelTimeInSeconds"] / 60)


def stretch_verdict(loop):
    """Sets loop["qualifies"] from the stretch bar; returns the warning when it doesn't qualify."""
    near = min(v for v in (loop.get("approachMin"), loop.get("approachEndMin"), 10 ** 6) if v is not None)
    why = []
    if min(loop["loopMin"], loop["backMin"]) < STRETCH_MIN:
        why.append(f"only {min(loop['loopMin'], loop['backMin'])} min long (needs {STRETCH_MIN}+)")
    if (loop.get("twisty") or 0) < STRETCH_MIN_CURVES:
        why.append(f"Curves {loop.get('twisty')} (needs {STRETCH_MIN_CURVES}+)")
    if near != 10 ** 6 and near > STRETCH_APPROACH_MAX and not loop.get("area"):
        why.append(f"{near} min from home (needs {STRETCH_APPROACH_MAX} or less)")
    loop["qualifies"] = not why
    return ["not shown in the app: " + "; ".join(why)] if why else []


def _build_route(loop, key, home, extra, fetch=http_fetch, log=print):
    is_gpx = bool(loop.get("gpx"))
    if is_gpx:
        (coords, instr, length_m, time_s, sections), score = build_gpx_loop(loop, key, fetch, log)
    else:
        (coords, instr, length_m, time_s, sections), score = build_waypoint_loop(loop, key, extra, fetch, log)
    is_loop = loop.get("isLoop", True)
    instr = finish_instructions(instr, is_loop, is_stretch(loop))
    spurs = find_spurs(coords, loop["via"]) if not is_gpx else []  # a GPX's own out-and-backs are intentional
    keep, cut = out_and_back_choices(loop, log=lambda *_: None)
    for sp in spurs:
        sp["curves"] = twisty_score(segment(coords, sp["atM"], sp["atM"] + sp["lengthM"]))
        v = sp["nearVia"]
        if v in cut:
            continue
        if v in keep:
            sp["kept"] = "you asked to keep it"
        elif sp["curves"] >= UTURN_KEEP_CURVES:
            sp["kept"] = "curvy road"
        elif v and sp["lengthM"] >= UTURN_MOVE_MAX_M:
            place = scenery(sp["tip"], fetch, log)
            if place:
                sp["kept"], sp["leadsTo"] = f"leads to {place}", place
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    route_doc = {"id": loop["id"], "builtAt": now, "lengthM": round(length_m), "timeS": round(time_s),
                 "coords": coords, "instructions": instr, "spurs": spurs}
    if not is_stretch(loop):  # stretches are short: no gas lookup
        time.sleep(0.3)
        fuel = fuel_along(coords, key, fetch, log)
        if fuel is not None:
            route_doc["fuel"] = fuel
        time.sleep(0.3)
        food = food_along(coords, time_s, key, fetch, log)
        if food is not None:  # couldn't ask: leave it out, so the next build fills it in
            route_doc["food"] = food
        route_doc["pitStops"] = pit_stops(route_doc)
    limits = speed_limits(sections, coords)
    if limits:
        route_doc["limits"] = limits
    route_doc["town"] = town_spans(coords, sections)
    camps = camps_along(coords, instr, fetch, log)
    score_drive(loop, [{**route_doc, "camps": camps or []}])
    if camps is None:  # couldn't ask: rated without the campground check until the next build fills it in
        loop.pop("curvesKey")
    else:
        route_doc["camps"] = camps
        if limits:
            route_doc["limits"] = outside(limits, camps)

    loop["loopMin"] = round(time_s / 60)
    loop["loopMi"] = round(length_m / 1609.344)
    loop["roads"] = roads_driven(instr)
    stops = stops_along(coords, fetch, log)
    if stops is not None:  # couldn't ask: leave it out, so the next build fills it in
        loop["stops"] = stops
    else:
        loop.pop("stops", None)
    loop["routeBuilt"] = True
    loop["builtAt"] = now
    loop["buildKey"] = build_key(loop)
    warn = section_warnings(sections, coords)
    if score is not None:
        loop["gpxMatch"] = round(score, 3)
        if score < FIDELITY_OK:
            warn.append(f"only {score:.0%} of the route matches your GPX; check the map")

    if home:  # timing the drive from home is a bonus: never lose a built loop over it
        time.sleep(0.3)
        try:
            loop["approachMin"] = approach_min(home, loop["start"], key, fetch)
            loop["approachKey"] = APPROACH_VERSION
            if ends_away(loop):  # a one-way day trip: the drive home is from its far end
                time.sleep(0.3)
                loop["approachEndMin"] = approach_min(home, loop["end"], key, fetch)
        except RuntimeError as e:
            warn.append(f"couldn't time the drive from home ({str(e)[:120]}); kept the old time")
    return route_doc, warn


def ends_away(loop):
    """A one-way day trip that ends away from its start: timed from home at both ends (approachEndMin)."""
    return bool(loop.get("dayTrip") and loop.get("end") and not is_stretch(loop))


def day_max(loop):
    return DAY_TRIP_MAX if loop.get("dayTrip") else LOOP_MAX


def limit_warnings(loop, route_doc):
    w = []
    if is_stretch(loop):
        pass  # build_stretch checks the stretch bar
    elif not LOOP_MIN <= loop["loopMin"] <= day_max(loop):
        w.append(f"{'loop' if loop.get('isLoop', True) else 'route'} time {loop['loopMin']} min is outside {LOOP_MIN}-{day_max(loop)} min")
    if loop.get("approachMin") and loop["approachMin"] > APPROACH_MAX and not loop.get("area"):
        w.append(f"approach {loop['approachMin']} min is over ~3 h")
    for s in route_doc["spurs"]:
        where = f"via #{s['nearVia']}" if s["nearVia"] else f"near {s['tip'][1]},{s['tip'][0]}"
        if s.get("kept"):
            w.append(f"drives ~{s['lengthM'] / 1000:.1f} km out and back ({where}), kept: {s['kept']}")
        else:
            hint = f"; to keep it anyway add {s['nearVia']} to keepOutAndBack" if s["nearVia"] else ""
            w.append(f"drives ~{s['lengthM'] / 1000:.1f} km out and back ({where}); move that point onto the loop{hint}")
    return w


_APPROACH_NOTES = ("couldn't time the drive from home", "not shown in the app:", "approach ")


def camp_boxes(elements):
    """Campsites and RV parks from OpenStreetMap -> [(west, south, east, north)]. Walk-in backcountry sites
    and mobile home parks tagged as RV parks are left out: neither puts campers on the road."""
    out = []
    for el in elements:
        t = el.get("tags", {})
        if t.get("tourism") not in ("camp_site", "caravan_site", "camp_pitch") or t.get("backcountry") == "yes" \
                or re.search(r"mobile home", t.get("name", ""), re.I):
            continue
        b = el.get("bounds")
        if b:
            out.append((b["minlon"], b["minlat"], b["maxlon"], b["maxlat"]))
        elif "lon" in el:
            out.append((el["lon"], el["lat"], el["lon"], el["lat"]))
    return out


def camp_spans(coords, instructions, boxes):
    """[[startM, endM], ...] where the route is on a campground road: within CAMP_NEAR_M of campsites and not a
    numbered highway (a highway past an RV park is still a highway). A road mostly lined with sites counts whole."""
    total = line_length(coords)
    turns = [0.0] + [float(i["d"]) for i in instructions] + [total]
    highway = [False] + [any(HIGHWAY_NO.match(r) for r in i.get("roads", [])) for i in instructions]
    legs = [(a, z) for a, z, hw in zip(turns, turns[1:], highway) if z > a and not hw]
    near = []
    for p, m, _ in resample(coords, 50.0):
        for w, s, e, n in boxes:
            if s - 0.01 < p[1] < n + 0.01 and w - 0.01 < p[0] < e + 0.01 \
                    and haversine(p, (min(max(p[0], w), e), min(max(p[1], s), n))) <= CAMP_NEAR_M:
                near.append(m)
                break
    found = []
    for a, z in legs:
        on = [m for m in near if a <= m < z]
        if not on:
            continue
        if len(on) * 50 >= CAMP_LEG_SHARE * (z - a):
            found.append([a, z])
            continue
        run = [on[0], on[0] + 50]
        for m in on[1:]:
            if m - run[1] > CAMP_GAP_M:
                found.append(run)
                run = [m, m]
            run[1] = min(m + 50, z)
        found.append(run)
    merged = []
    for a, z in sorted(found):
        if merged and a - merged[-1][1] <= 1:
            merged[-1][1] = max(z, merged[-1][1])
        else:
            merged.append([a, z])
    return [[round(a), round(z)] for a, z in merged if z - a >= CAMP_MIN_M]


def camps_along(coords, instructions, fetch=http_fetch, log=print):
    """camp_spans from OpenStreetMap, or None if it couldn't be asked."""
    m = 0.01
    bb = (f"({min(p[1] for p in coords) - m:.3f},{min(p[0] for p in coords) - m:.3f},"
          f"{max(p[1] for p in coords) + m:.3f},{max(p[0] for p in coords) + m:.3f})")
    url = "?" + urllib.parse.urlencode({"data": f"[out:json][timeout:60];{CAMP_QUERY}{bb};out bb;"})
    err = None
    for base in OVERPASS:
        try:
            data = fetch(base + url)
        except (RuntimeError, KeyRejected, ValueError) as e:
            err = e
            continue
        if isinstance(data, dict) and "elements" in data and "error" not in str(data.get("remark", "")):
            return camp_spans(coords, instructions, camp_boxes(data["elements"]))
        err = "no data"
    log(f"      couldn't look up campgrounds ({str(err)[:80]})")
    return None


def town_spans(coords, sections, built=None):
    """TomTom's 'urban' sections as [[startM, endM], ...] along `coords`. When the sections came with another
    copy of the line (`built`), they're matched by place."""
    if built is not None:
        pts = [p for s in sections if s.get("sectionType") == "URBAN" and "endPointIndex" in s
               for p, _, _ in resample(built[s.get("startPointIndex", 0):s["endPointIndex"] + 1], 10.0)]
        grid, out = Grid(pts), []
        for p, m, _ in resample(coords, 25.0):
            if grid.near(p, 25.0):
                if out and m - out[-1][1] <= 60:
                    out[-1][1] = m
                else:
                    out.append([m, m])
        return [[round(a), round(z)] for a, z in out if z - a >= 50]
    from itertools import accumulate
    cum = [0.0, *accumulate(haversine(a, b) for a, b in zip(coords, coords[1:]))]
    return [[round(cum[s["startPointIndex"]]), round(cum[min(s["endPointIndex"], len(cum) - 1)])] for s in sections
            if s.get("sectionType") == "URBAN" and "startPointIndex" in s and "endPointIndex" in s]


def ask_town_spans(coords, key, fetch=http_fetch, log=print):
    """(town stretches of a saved route, TomTom requests made): one request that retraces the line, or up to
    three if it needs pins along the way. (None, n) if nothing follows the line closely enough."""
    line = thin(coords, 60)
    if haversine(line[0], line[-1]) < 100:  # a loop: end short of the start so the route isn't zero-length
        while len(line) > 2 and haversine(line[0], line[-1]) < 100:
            line.pop()
    best = 0.0
    for n, (how, pins) in enumerate((("supporting", line), ("via", 3000), ("via", 1000)), 1):  # as build_gpx_loop does
        if n > 1:
            time.sleep(0.3)
        try:
            if how == "supporting":
                r = route([line[0], line[-1]], key, route_type="fastest", instructions=False, supporting=line, fetch=fetch)
            else:
                r = route([line[0], *every(line, pins)[:140], line[-1]], key, route_type="fastest", instructions=False, fetch=fetch)
        except RuntimeError as e:
            log(f"      couldn't retrace the route ({str(e)[:80]})")
            continue
        built, _, _, _, sections = parse_route(r)
        match = fidelity(coords, built)
        best = max(best, match)
        if match >= 0.9:
            return town_spans(coords, sections, built), n
    log(f"      couldn't look up town streets (the closest retraced route matches {best:.0%}); rated without them")
    return None, 3


def score_drive(loop, docs):
    """Sets a drive's Curves rating and curvy miles from its route file(s), which need `camps` (and `town` if known).
    A stretch is rated by its less curvy direction. Speed limits on campground roads are dropped: TomTom
    gives the 60-70 mph default there, not what's posted."""
    got = []
    for rd in docs:
        back = [[s["backM"] - (s["endM"] - s["atM"]), s["backM"]] for s in rd.get("spurs", []) if "backM" in s]
        got.append(drive_curves(rd["coords"], rd.get("town") or [], rd["camps"], back))
        if rd.get("limits"):
            rd["limits"] = outside(rd["limits"], rd["camps"])
    loop["twisty"], loop["curvyMi"] = min(g[0] for g in got), min(g[2] for g in got)
    loop["curvesKey"] = CURVES_VERSION


def outside(limits, spans):
    """Speed limits [[startM, endM, mph], ...] with the parts inside `spans` cut out."""
    for a, z in spans:
        limits = [[x, y, mph] for s, e, mph in limits for x, y in ((s, min(e, a)), (max(s, z), e)) if y > x]
    return limits


def fill_curves(loops, key, fetch=http_fetch, log=print):
    """Re-scores built drives whose Curves came from an older CURVES_VERSION, from their saved routes: no
    rerouting. The first time, each route costs one to three TomTom requests (town streets) and one OpenStreetMap
    request (campgrounds); both answers are saved. Without the campground answer a drive keeps its
    old rating until the next build; without the town one it's rated anyway and asked about again. Returns (drives scored, TomTom requests made)."""
    n = asked = 0
    for loop in loops:
        if loop.get("curvesKey") == CURVES_VERSION or not loop.get("routeBuilt") or needs_build(loop):
            continue
        files = [ROUTES_DIR / f"{loop['id']}.json"] + ([ROUTES_DIR / f"{loop['id']}-rev.json"] if is_stretch(loop) else [])
        docs, ok = [json.loads(f.read_text()) for f in files], True
        for rd in docs:
            if rd.get("camps") is None:
                rd["camps"] = camps_along(rd["coords"], rd.get("instructions", []), fetch, log)
                if rd.get("limits"):
                    rd["limits"] = outside(rd["limits"], rd["camps"] or [])
            if rd.get("town") is None and key:
                rd["town"], used = ask_town_spans(rd["coords"], key, fetch, log)
                asked += used
                time.sleep(0.3)
            ok = ok and rd.get("camps") is not None
        was = loop.get("twisty")
        if ok:
            score_drive(loop, docs)
            if any(rd.get("town") is None for rd in docs):  # rated, but ask again next build
                loop.pop("curvesKey")
            if is_stretch(loop):
                loop["warnings"] = [w for w in loop.get("warnings", []) if not w.startswith("not shown in the app:")] + stretch_verdict(loop)
            n += 1
            log(f"  {loop['id']}: Curves {was} -> {loop['twisty']}, {loop['curvyMi']} curvy mi")
        for f, rd in zip(files, docs):
            f.write_text(json.dumps({k: v for k, v in rd.items() if v is not None}, separators=(",", ":")))
    return n, asked


def retime(loop, key, home, fetch=http_fetch, log=print):
    """Re-time the drive from home to a built drive's start (and a stretch's far end) without rerouting it:
    one or two TomTom requests instead of a rebuild. Refreshes the stretch bar and the approach notes."""
    try:
        start = approach_min(home, loop["start"], key, fetch)
        end = None
        if is_stretch(loop) or ends_away(loop):
            time.sleep(0.3)
            end = approach_min(home, loop["end"], key, fetch)
    except RuntimeError as e:
        log(f"      couldn't re-time {loop['id']} ({str(e)[:80]}); kept the old time")
        return False
    was = (loop.get("approachMin"), loop.get("approachEndMin"))
    loop["approachMin"] = start
    if end is not None:
        loop["approachEndMin"] = end
    loop["approachKey"] = APPROACH_VERSION
    notes = [w for w in loop.get("warnings", []) if not w.startswith(_APPROACH_NOTES)]
    if is_stretch(loop):
        notes += stretch_verdict(loop)
    if start > APPROACH_MAX and not loop.get("area"):
        notes.append(f"approach {start} min is over ~3 h")
    loop["warnings"] = notes
    log(f"  re-timed {loop['id']}: {was[0]} -> {start} min" + (f" (far end {was[1]} -> {end})" if end is not None else ""))
    return True


def stale_times(loops, home):
    """Built drives timed from home before APPROACH_VERSION changed."""
    return [l for l in loops if home and l.get("routeBuilt") and l.get("approachKey") != APPROACH_VERSION]


def fill_stops(loops, fetch=http_fetch, log=print):
    """Stops for built drives that don't have them yet, from their saved routes: OpenStreetMap only,
    no TomTom requests, so adding the field doesn't need a full rebuild. Returns how many were filled."""
    n = 0
    for loop in loops:
        f = ROUTES_DIR / f"{loop['id']}.json"
        if "stops" in loop or not loop.get("routeBuilt") or needs_build(loop) or not f.exists():
            continue
        stops = stops_along(json.loads(f.read_text())["coords"], fetch, log)
        if stops is not None:
            loop["stops"] = stops
            n += 1
            log(f"  stops for {loop['id']}: {', '.join(stops) or 'none'}")
        time.sleep(1)  # be gentle with the free Overpass servers
    return n


def fill_pit_stops(loops, key, fetch=http_fetch, log=print):
    """Gas, food and pit stops for built drives that don't have food yet, from their saved routes, no rerouting:
    2 TomTom requests for gas, plus 1 for food on drives of an hour or more.
    Returns (drives filled, TomTom requests made)."""
    n = asked = 0
    for loop in loops:
        f = ROUTES_DIR / f"{loop['id']}.json"
        if is_stretch(loop) or not loop.get("routeBuilt") or needs_build(loop) or not f.exists():
            continue
        rd = json.loads(f.read_text())
        if "food" in rd:
            continue
        fuel = fuel_along(rd["coords"], key, fetch, log)  # older builds asked about the loop whole: redo
        asked += len(FUEL_PIECES)
        if rd.get("timeS", 0) >= FOOD_MIN_ROUTE_S:
            asked += 1
        food = food_along(rd["coords"], rd.get("timeS", 0), key, fetch, log)
        if fuel is None or food is None:
            continue
        rd["fuel"], rd["food"] = fuel, food
        rd["pitStops"] = pit_stops(rd)
        f.write_text(json.dumps(rd, separators=(",", ":")))
        n += 1
        log(f"  {loop['id']}: {len(fuel)} gas station(s), {len(food)} place(s) to eat; pit stops: " + (", ".join(f"{p['kind']} {p['name']}" for p in rd["pitStops"]) or "none"))
    return n, asked


def needs_build(loop):
    return not loop.get("routeBuilt") or loop.get("buildKey") != build_key(loop) \
        or not (ROUTES_DIR / f"{loop['id']}.json").exists() \
        or (is_stretch(loop) and not (ROUTES_DIR / f"{loop['id']}-rev.json").exists())


def main(argv=None, fetch=http_fetch):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", help="loop ids to build (default: all)")
    ap.add_argument("--pending", action="store_true", help="only build new or edited loops")
    ap.add_argument("--home", default=os.environ.get("DRIVE_MODE_HOME") or None,
                    help='"lng,lat" to re-time approaches (not saved anywhere)')
    ap.add_argument("--windingness", choices=["low", "high"])
    ap.add_argument("--hilliness", choices=["low", "high"])
    args = ap.parse_args(argv)

    _summary.clear()
    key = (os.environ.get("TOMTOM_KEY") or "").strip()
    if not key:
        sys.exit("Set TOMTOM_KEY first:  export TOMTOM_KEY=your_key")
    home = [float(x) for x in args.home.split(",")] if args.home else None
    extra = {k: v for k, v in (("windingness", args.windingness), ("hilliness", args.hilliness)) if v}

    doc = json.loads(LOOPS_FILE.read_text())
    ROUTES_DIR.mkdir(parents=True, exist_ok=True)
    save = lambda: LOOPS_FILE.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")

    new_ids = import_inbox(doc, key, fetch)
    if new_ids:
        save()

    loops = doc["loops"]
    if args.only:
        unknown = set(args.only) - {l["id"] for l in loops}
        if unknown:
            sys.exit(f"Unknown loop id(s): {', '.join(sorted(unknown))}")
        todo = [l for l in loops if l["id"] in args.only or l["id"] in new_ids]
    elif args.pending:
        todo = [l for l in loops if needs_build(l)]
    else:
        todo = list(loops)
    filled = fill_stops(loops, fetch)
    if filled:
        save()
    pits, asked = fill_pit_stops(loops, key, fetch)
    if pits:
        print(f"Added pit stops to {pits} drive(s) ({asked} TomTom request(s)).")
    scored, asked = fill_curves([l for l in loops if l not in todo], key, fetch)
    if scored or asked:
        save()
        print(f"Re-scored Curves for {scored} drive(s) ({asked} TomTom request(s)).")
    retimed = 0
    for loop in stale_times([l for l in loops if l not in todo], home):  # cheap: no rerouting
        retimed += retime(loop, key, home, fetch)
        save()
        time.sleep(0.3)
    if not todo:
        if retimed:
            print(f"Nothing to build. Re-timed {retimed} drive(s) from home.")
            write_summary([f"## Routes: nothing to build, re-timed {retimed} drive(s) from home", *_summary])
            return 0
        print("Nothing to build." + (f" Added stops to {filled} drive(s)." if filled else ""))
        write_summary(["## Routes: nothing new to build (all loops up to date)"])
        return 0

    problems = failed = built = 0
    for i, loop in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {loop['id']}")
        try:
            rd, warn = build_one(loop, key, home, extra, fetch)
        except KeyRejected as e:
            gh("error", str(e))
            write_summary(["## Route build stopped", *_summary])
            return 1
        except (RuntimeError, ValueError, KeyError, OSError) as e:
            print(f"      FAILED: {e}")
            gh("error", f"{loop['id']}: {e}")
            failed += 1
            continue
        built += 1
        rev = rd.pop("reverse", None)
        (ROUTES_DIR / f"{loop['id']}.json").write_text(json.dumps(rd, separators=(",", ":")))
        if rev:
            (ROUTES_DIR / f"{loop['id']}-rev.json").write_text(json.dumps(rev, separators=(",", ":")))
        warn += limit_warnings(loop, rd)
        loop["warnings"] = warn
        print(f"      {loop['loopMin']} min, {loop['loopMi']} mi, {len(rd['instructions'])} turns")
        for w in warn:
            print(f"      ! {w}")
            gh("warning", f"{loop['id']}: {w}")
            problems += 1
        save()
        time.sleep(0.3)  # free tier allows ~5 requests/second

    print(f"\nDone. Built {built}, failed {failed}, {problems} warning(s)"
          + (f", re-timed {retimed} from home" if retimed else "") + ". Commit data/ and push to update the site.")
    write_summary([f"## Routes: built {built}, failed {failed}, {problems} warning(s)"
                   + (f", re-timed {retimed}" if retimed else ""), *_summary])
    return 1 if failed and not built else 0


if __name__ == "__main__":
    sys.exit(main())
