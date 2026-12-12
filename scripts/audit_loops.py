#!/usr/bin/env python3
"""Audit the built drives with the road-discovery scoring (curve-taste project, docs/taste-model.md).

Not part of the automatic build: run it by hand. For each drive in data/loops.json it:
  1. Splits the built route (data/routes/<id>.json) into sections by road, from its turn list:
     turns merged by road (route number first), a run of short streets in a row kept as one
     section (a subdivision or a town), long roads cut into pieces of at most ~2.5 mi so a weak
     part of a long road shows up.
  2. Scores each section the way scripts/discover_roads.py scores an OSM section: curves, wooded
     (ESA WorldCover), hills (terrain tiles), stops nearby, and the maze / town / built-up penalties.
     A TomTom route has no OSM node ids, so the OSM signals are matched by position: side streets
     are residential-street junctions within 20 m of the route, and the share of the section that
     isn't on a mapped through road (trunk..unclassified) tells residential streets apart. A section
     on residential streets with a turn every ~half mile or less is a subdivision maze and is
     penalised like one.
  3. Flags weak sections (low score) with the reasons: straight, town / built-up, subdivision
     streets, open and flat.
  4. For each run of weak sections, looks for better OSM sections nearby (scored the same way,
     not already on the route) that could replace it, with suggested via points and a rough time
     change (straight-line distance x 1.35 for the connecting roads, at 45 mph).
  5. Writes discovery/audit.md (the report; --md to put it elsewhere), discovery/audit.html (a map)
     and discovery/audit.json.

Usage:
  python scripts/audit_loops.py                      # every drive
  python scripts/audit_loops.py --only loop-preston  # one or more ids (comma-separated)
  python scripts/audit_loops.py --skip loop-a,loop-b # leave some out
  python scripts/audit_loops.py --offline            # no WorldCover / terrain fetches (cache only)
  python scripts/audit_loops.py --skip <ids> --md docs/drive-audit.md --checked routed.txt
      # the committed report; routed.txt has 'id|road|minutes' lines (swap time changes routed with OSRM)

Overpass tiles (roads, side streets, stops) are shared with discover_roads.py in .cache/discover/;
the first run in a new area fetches them (slow: Overpass queues). The home location is never used.

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_loops import haversine, is_stretch, line_length, point_along, resample  # noqa: E402
import discover_roads as D  # noqa: E402
from ratings import norm_road, section_coords  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOOPS_FILE = ROOT / "data" / "loops.json"
ROUTES_DIR = ROOT / "data" / "routes"
MI = 1609.344

MIN_SECTION_M = 0.75 * MI   # shorter roads join a run of short streets, or the section before them
MAX_SECTION_M = 2.5 * MI    # longer roads are cut into equal pieces no longer than this
ROUTE_NUM = ("FM", "RM", "SH", "TX", "US", "CR", "PR", "OK", "SR", "PW", "PARK", "AR", "HWY")

ON_ROAD_M = 25.0            # a route sample this close to a mapped through road is on it
SIDE_NEAR_M = 20.0          # a residential junction this close to the route joins it
STREET_TURNS_PER_MI = 1.5   # residential streets with this many turns per mile or more: a maze
STREET_MAZE = 2.0           # ...which halves the score this many times (score / 4)

WEAK = 0.25                 # section score below this is weak (the top 5% of OSM sections score 0.26+)
GOOD = 0.8                  # this or more is a good road (the top 1% of OSM sections: 0.83+)
CAND_MIN = 0.6              # a swap candidate scores at least this...
CAND_GAIN = 2.0             # ...and at least this many times the weak run it would replace
CAND_MIN_MI = 0.75
RUN_MAX_MI = 5.0            # a run of weak sections to replace is at most this long
NEAR_KM = 8.0               # how far from a weak run to look
AREA_MARGIN = 0.08          # degrees round a route to load OSM tiles for (~8 km)
DETOUR = 1.35               # road distance / straight-line distance for connecting roads
MPH = 45.0
ON_ROUTE_M = 60.0           # a candidate within this of the route along CAND_ON_ROUTE of it is already driven
CAND_ON_ROUTE = 0.3

# rough flags
STRAIGHT_DEG_MI = 20
BUILT_FLAG = 0.16           # two halvings' worth would be 0.24; one is enough to call it town
TOWN_FLAG = 30
OPEN_WOODED = 0.15
FLAT_FT_MI = 60
MAZE_SIDE_PER_MI = 6


# ---------------------------------------------------------------- sections
def road_of(ins):
    """The name to file a turn under: its signed route number if there is one, else the street
    (the same rule as the app's Rate the roads list, js/ratings.js roadOf)."""
    for r in ins.get("roads", []) or []:
        w = norm_road(r).split()
        if len(w) >= 2 and w[0] in ROUTE_NUM and any(ch.isdigit() for ch in w[1]):
            return norm_road(r)
    return ins.get("street") or (ins.get("roads") or [""])[0] or ""


def road_spans(route):
    """Turn list -> [{road, fromM, toM, turns}] in driving order, adjacent turns onto the same
    road merged. `turns` counts the instructions inside the span (each one a turn or junction)."""
    ins = route.get("instructions", [])
    total = route.get("lengthM") or line_length(route["coords"])
    spans = []
    for i, x in enumerate(ins):
        a = x["d"]
        z = ins[i + 1]["d"] if i + 1 < len(ins) else total
        road = road_of(x)
        if z <= a:
            continue
        if spans and spans[-1]["toM"] == a and norm_road(spans[-1]["road"] or "?") == norm_road(road or "?"):
            spans[-1]["toM"] = z
            spans[-1]["turns"] += 1
        else:
            spans.append({"road": road or "(unnamed)", "names": [road or "(unnamed)"], "fromM": a, "toM": z, "turns": 1})
    if spans and spans[0]["fromM"] > 0:
        spans[0]["fromM"] = 0
    return spans


def split_even(span, max_m=MAX_SECTION_M):
    """Cut a long span into equal pieces no longer than max_m (turns go to the first piece)."""
    n = max(1, math.ceil((span["toM"] - span["fromM"]) / max_m - 1e-9))
    step = (span["toM"] - span["fromM"]) / n
    out = []
    for k in range(n):
        piece = dict(span, fromM=span["fromM"] + k * step, toM=span["fromM"] + (k + 1) * step,
                     turns=span["turns"] if k == 0 else 0)
        if n > 1:
            piece["part"] = f"{k + 1}/{n}"
        out.append(piece)
    return out


def route_sections(route, min_m=MIN_SECTION_M, max_m=MAX_SECTION_M):
    """The route cut into sections covering all of it: [{road, names, fromM, toM, turns, part?}].
    Roads of min_m or more stand alone (long ones cut up); a run of shorter roads in a row is one
    section ("Summit Dr, Knollridge Dr, ..."); a short road between two long ones joins the section
    before it (or after, at the start)."""
    out, run = [], []

    def flush():
        nonlocal run
        if not run:
            return
        names = []
        for s in run:
            if s["road"] not in names:
                names.append(s["road"])
        merged = {"road": ", ".join(names[:3]) + (", ..." if len(names) > 3 else ""), "names": names,
                  "fromM": run[0]["fromM"], "toM": run[-1]["toM"], "turns": sum(s["turns"] for s in run)}
        if merged["toM"] - merged["fromM"] >= min_m or not out:
            out.extend(split_even(merged, max_m) if len(run) == 1 else [merged])
        else:  # a short connector: part of the section before
            prev = out[-1]
            prev["toM"] = merged["toM"]
            prev["turns"] += merged["turns"]
        run = []

    for s in road_spans(route):
        if s["toM"] - s["fromM"] >= min_m:
            flush()
            out.extend(split_even(s, max_m))
        else:
            run.append(s)
    flush()
    # a short first section (before the first long road) folds into the next one
    if len(out) > 1 and out[0]["toM"] - out[0]["fromM"] < min_m:
        first = out.pop(0)
        out[0]["fromM"], out[0]["turns"] = first["fromM"], out[0]["turns"] + first["turns"]
    for s in out:
        s["fromM"], s["toM"] = round(s["fromM"]), round(s["toM"])
    return out


# ---------------------------------------------------------------- OSM context
class PointGrid:
    """Points on a ~200 m grid for 'anything within r metres?' questions."""
    CELL = 0.002

    def __init__(self, pts=()):
        self.g = {}
        for p in pts:
            self.add(p)

    def add(self, p, item=None):
        self.g.setdefault((math.floor(p[0] / self.CELL), math.floor(p[1] / self.CELL)), []).append(
            (p, p if item is None else item))

    def within(self, p, r):
        """Items of the points within r metres of p (r up to ~200 m)."""
        gx, gy = math.floor(p[0] / self.CELL), math.floor(p[1] / self.CELL)
        return [it for cx in (gx - 1, gx, gx + 1) for cy in (gy - 1, gy, gy + 1)
                for q, it in self.g.get((cx, cy), ()) if haversine(p, q) <= r]

    def near(self, p, r):
        return bool(self.within(p, r))


def expand(bbox, m):
    return (bbox[0] - m, bbox[1] - m, bbox[2] + m, bbox[3] + m)


def bbox_of(coords):
    xs, ys = [c[0] for c in coords], [c[1] for c in coords]
    return min(xs), min(ys), max(xs), max(ys)


class Area:
    """The OSM roads, residential junctions and stops round one route (cached Overpass tiles)."""

    def __init__(self, bbox, tile=None, log=print, fetch=True):
        self.missing = []

        def cached(kind, t, q, compact=None):
            f = D.CACHE / f"{kind}_{t[0]}_{t[1]}_{t[2]}_{t[3]}.json"
            if not fetch and not f.exists():
                self.missing.append((kind, t))
                return {"elements": []}
            return D.cached_tile(kind, t, q, log=log, compact=compact)
        tile = tile or cached
        self.bbox = bbox
        ways, side_ids, stop_els, camp_els = {}, set(), [], []
        for t in D.tiles(bbox):
            for el in tile("roads", t, D.roads_query(t))["elements"]:
                if el["type"] == "way":
                    ways[el["id"]] = el
            side_ids |= {el["id"] for el in tile("sidestreets", t, D.side_streets_query(t))["elements"]}
            stop_els += tile("stops", t, D.stops_query(t), compact=D.compact_stops)["elements"]
            camp_els += tile("camps", t, D.camps_query(t))["elements"]
        self.secs = D.split_sections(list(ways.values()))
        self.town_grid = D.junction_grid(self.secs)
        self.side_nodes = side_ids
        coord = {}
        for w in ways.values():
            for nid, g in zip(w["nodes"], w.get("geometry") or []):
                if g:
                    coord[nid] = (g["lon"], g["lat"])
        self.side_pts = PointGrid([coord[n] for n in side_ids if n in coord])
        ends = {}
        for s in self.secs:
            for n in (s["nodes"][0], s["nodes"][-1]):
                ends[n] = ends.get(n, 0) + 1
        self.end_count = ends
        self.stops = D.StopsIndex(stop_els)
        self.camps = D.camp_boxes(camp_els)
        self._road_pts = None

    def road_pts(self):
        """Every mapped through road (paved, public) sampled every 20 m."""
        if self._road_pts is None:
            self._road_pts = PointGrid(p for s in self.secs for p, _, _ in resample(s["coords"], 20.0))
            for s in self.secs:  # resample skips the last point
                self._road_pts.add(tuple(s["coords"][-1]))
        return self._road_pts

    def dead_end(self, sec):
        """Whether one end of a section is a dead end (no other mapped road there)."""
        return any(self.end_count.get(n, 0) == 1 for n in (sec["nodes"][0], sec["nodes"][-1])) \
            and sec["nodes"][0] != sec["nodes"][-1]


# ---------------------------------------------------------------- scoring
def street_share(coords, road_pts, near=ON_ROAD_M):
    """Share of the line (50 m samples) that isn't on a mapped through road: residential or
    service streets, which discovery never fetches."""
    pts = [p for p, _, _ in resample(coords, 50.0)] or [tuple(coords[0])]
    return sum(not road_pts.near(p, near) for p in pts) / len(pts)


def side_streets(coords, side_pts, near=SIDE_NEAR_M):
    """Different residential-street junctions within `near` m of the line."""
    found = set()
    for p, _, _ in resample(coords, 15.0):
        found.update(side_pts.within(p, near))
    return len(found)


def section_score(sec, mode="loops"):
    """discover_roads.rank_score, plus the street maze: residential streets with a turn every
    ~2/3 mile or less (a subdivision) halve the score STREET_MAZE times."""
    s = D.rank_score(sec, mode)
    maze = 0.0
    if (sec.get("streetShare") or 0) >= 0.5 and (sec.get("turnsPerMi") or 0) >= STREET_TURNS_PER_MI:
        maze = STREET_MAZE * sec["streetShare"]
    return round(s / 2 ** maze, 3)


def flags(sec):
    """Plain reasons a section is weak (any can apply; only shown for weak sections)."""
    out = []
    if sec["degPerMi"] < STRAIGHT_DEG_MI and sec["longestRunMi"] < 0.25:
        out.append(f"straight ({sec['degPerMi']:.0f} deg/mi)")
    elif sec["curves"] <= 2 and sec["longestRunMi"] < 0.5:
        out.append(f"few curves ({sec['degPerMi']:.0f} deg/mi)")
    if (sec.get("streetShare") or 0) >= 0.5 and (sec.get("turnsPerMi") or 0) >= STREET_TURNS_PER_MI:
        out.append(f"subdivision / back streets ({sec['turnsPerMi']:.1f} turns/mi)")
    elif (sec.get("sideStreetsPerMi") or 0) >= MAZE_SIDE_PER_MI:
        out.append(f"side streets ({sec['sideStreetsPerMi']:.0f}/mi)")
    town = []
    if (sec.get("builtUp") or 0) >= BUILT_FLAG:
        town.append(f"{sec['builtUp'] * 100:.0f}% built within 3 km")
    if (sec.get("townJunctions") or 0) >= TOWN_FLAG:
        town.append(f"{sec['townJunctions']:.0f} junctions nearby")
    if town:
        out.append("town / built-up (" + ", ".join(town) + ")")
    if (sec.get("campRoad") or 0) >= 0.5:
        out.append("campground road")
    w, h = sec.get("wooded"), sec.get("hillsFtPerMi")
    if w is not None and h is not None and w < OPEN_WOODED and h < FLAT_FT_MI:
        out.append(f"open and flat ({w * 100:.0f}% wooded, {h:.0f} ft/mi)")
    return out


def score_route(route, area, trees=None, terrain=None, mode="loops"):
    """Sections of a built route with features, score, weak flag and reasons."""
    out = []
    coords = route["coords"]
    for s in route_sections(route):
        c = section_coords(coords, s["fromM"], s["toM"])
        if len(c) < 2:
            continue
        sec = D.score_section({"coords": c, "names": [n for n in (s["road"], *s["names"]) if n]}, terrain=terrain, town_grid=area.town_grid, trees=trees,
                              stops=area.stops, camps=area.camps)
        miles = max(sec["miles"], 0.01)
        sec.update({k: s[k] for k in ("road", "names", "fromM", "toM", "turns")})
        if "part" in s:
            sec["part"] = s["part"]
        sec["streetShare"] = round(street_share(c, area.road_pts()), 2)
        sec["sideStreetsPerMi"] = round(side_streets(c, area.side_pts) / miles, 1)
        sec["turnsPerMi"] = round(s["turns"] / miles, 1)
        sec["score"] = section_score(sec, mode)
        sec["weak"] = sec["score"] < WEAK
        sec["reasons"] = flags(sec) if sec["weak"] else []
        out.append(sec)
    return out


def route_summary(secs):
    """Length-weighted score and the miles in weak / good sections."""
    total = sum(s["miles"] for s in secs) or 1.0
    return {"miles": round(total, 1),
            "score": round(sum(s["score"] * s["miles"] for s in secs) / total, 3),
            "weakMi": round(sum(s["miles"] for s in secs if s["weak"]), 1),
            "goodMi": round(sum(s["miles"] for s in secs if s["score"] >= GOOD), 1),
            "weakShare": round(sum(s["miles"] for s in secs if s["weak"]) / total, 2),
            "goodShare": round(sum(s["miles"] for s in secs if s["score"] >= GOOD) / total, 2)}


def weak_runs(secs, max_mi=None):
    """Consecutive weak sections joined, up to `max_mi` a run (a swap replaces a few miles, not a
    whole drive): [(first index, last index)]."""
    max_mi = RUN_MAX_MI if max_mi is None else max_mi
    runs = []
    for i, s in enumerate(secs):
        if not s["weak"]:
            continue
        if runs and runs[-1][1] == i - 1 and sum(x["miles"] for x in secs[runs[-1][0]:i + 1]) <= max_mi:
            runs[-1] = (runs[-1][0], i)
        else:
            runs.append((i, i))
    return runs


# ---------------------------------------------------------------- swaps
def on_route_share(coords, route_pts, near=ON_ROUTE_M):
    pts = [p for p, _, _ in resample(coords, 50.0)] or [tuple(coords[0])]
    return sum(route_pts.near(p, near) for p in pts) / len(pts)


def curve_bound(sec, mode):
    """The most a section could score from its curves alone with every bonus at full."""
    twist = min(sec["degPerMi"] / D.TWIST_FULL_DEG_MI, 1.5) * min(sec["miles"] / D.TRUST_MI, 1.0)
    run = min(sec["longestRunMi"] / D.RUN_FULL_MI, 1.0)
    return (D.W_TWIST * twist + D.W_RUN * run) * (1 + D.W_WOODED + D.W_HILLS[mode] + D.W_STOPS)


def candidates(area, route_coords, trees=None, terrain=None, mode="loops", min_score=CAND_MIN, log=print):
    """Good OSM sections round the route that it doesn't drive yet, scored like discovery."""
    route_pts = PointGrid(p for p, _, _ in resample(route_coords, 25.0))
    box = expand(bbox_of(route_coords), AREA_MARGIN)
    out = []
    for s in area.secs:
        if not s["named"] or line_length(s["coords"]) < CAND_MIN_MI * MI:
            continue
        mid = s["coords"][len(s["coords"]) // 2]
        if not (box[0] <= mid[0] <= box[2] and box[1] <= mid[1] <= box[3]):
            continue
        quick = D.score_section(dict(s))
        if curve_bound(quick, mode) < min_score:
            continue
        if on_route_share(s["coords"], route_pts) >= CAND_ON_ROUTE:
            continue
        sec = D.score_section(dict(s), None, terrain, area.side_nodes, area.town_grid, trees, area.stops, area.camps)
        sec["score"] = D.rank_score(sec, mode)
        if sec["score"] >= min_score:
            sec["deadEnd"] = area.dead_end(s)
            out.append(sec)
    out.sort(key=lambda s: -s["score"])
    return out


def min_dist(a_pts, b_pts):
    return min(haversine(p, q) for p in a_pts for q in b_pts)


def along(coords, frac):
    p = point_along(coords, line_length(coords) * frac)
    return [round(p[0], 4), round(p[1], 4)]


def via_positions(route_coords, vias):
    """Metres along the route nearest each via point."""
    samples = resample(route_coords, 25.0)
    return [min(samples, key=lambda s: haversine(s[0], v))[1] for v in vias]


def via_note(run_from, run_to, via_m):
    """Where suggested vias go in the drive's via list (1-based, as the builder and SETUP.md count)."""
    inside = [i + 1 for i, m in enumerate(via_m) if run_from - 200 <= m <= run_to + 200]
    if inside:
        return "replace via " + " and ".join(map(str, inside))
    before = sum(m < run_from for m in via_m)
    if before == 0:
        return "insert before via 1"
    if before == len(via_m):
        return f"insert after via {before}"
    return f"insert between via {before} and via {before + 1}"


def swap_options(run_secs, route_coords, cands, near_km=NEAR_KM, gain=CAND_GAIN, top=3, max_add_min=20):
    """Candidates that could replace a run of weak sections: [{...candidate, addMin, viaPoints}]."""
    a_m, z_m = run_secs[0]["fromM"], run_secs[-1]["toM"]
    run_c = section_coords(route_coords, a_m, z_m)
    run_mi = sum(s["miles"] for s in run_secs)
    run_score = sum(s["score"] * s["miles"] for s in run_secs) / max(run_mi, 0.01)
    P, Q = run_c[0], run_c[-1]
    run_pts = [p for p, _, _ in resample(run_c, 400.0)] + [tuple(Q)]
    out = []
    for c in cands:
        if c["score"] < max(gain * run_score, CAND_MIN):
            continue
        cc = c["coords"]
        c_pts = [p for p, _, _ in resample(cc, 400.0)] + [tuple(cc[-1])]
        d = min_dist(run_pts, c_pts)
        if d > near_km * 1000:
            continue
        A, B = cc[0], cc[-1]
        clen = line_length(cc)
        if c.get("deadEnd"):
            # in and back out from the end that's joined to the network
            entry = A if haversine(P, A) + haversine(A, Q) <= haversine(P, B) + haversine(B, Q) else B
            new_m = DETOUR * (haversine(P, entry) + haversine(entry, Q)) + 2 * clen
            driven = 2 * clen
            far = cc if entry is A else cc[::-1]
            vias = [along(far, 0.9)]
        else:
            fwd = haversine(P, A) + haversine(B, Q)
            rev = haversine(P, B) + haversine(A, Q)
            oriented = cc if fwd <= rev else cc[::-1]
            new_m = DETOUR * min(fwd, rev) + clen
            driven = clen
            vias = [along(oriented, 0.2), along(oriented, 0.8)] if clen > 1.5 * MI else [along(oriented, 0.5)]
        add_min = (new_m - run_mi * MI) / MI / MPH * 60
        if add_min > max_add_min:
            continue
        value = (c["score"] - run_score) * min(c["miles"], max(run_mi, 1.0)) - max(add_min, 0) / 30
        out.append(dict(c, addMin=round(add_min), viaPoints=vias, distKm=round(d / 1000, 1),
                        drivenMi=round(driven / MI, 2), connectMi=round((new_m - driven) / MI, 2),
                        value=round(value, 3)))
    out.sort(key=lambda c: -c["value"])
    return out[:top]


# ---------------------------------------------------------------- audit
MAX_SWAPS = 3               # swap ideas per drive (the best few, one per weak run, different roads)
SAME_ROAD_M = 300           # two candidates this close are the same road (pieces of PW 4153)
OVERLAP_DROP = 0.6          # a drive this much on a better drive's roads may be worth dropping
FINE_SCORE, FINE_WEAK = 0.5, 0.4
DROP_SCORE, DROP_GOOD = 0.2, 0.1


def pick_swaps(fixes, summary=None, n=MAX_SWAPS, min_gain=0.01):
    """The best swap ideas for a drive: greedy by value, at most one per weak run, different roads,
    and only ones that raise the drive's score once the connecting roads are counted (when
    `summary` is given). Returns [(fix index, option)]."""
    pairs = sorted(((o["value"], k, o) for k, f in enumerate(fixes) for o in f["options"]), key=lambda x: -x[0])
    picked, runs = [], set()
    for _, k, o in pairs:
        if len(picked) == n:
            break
        if k in runs or o["value"] <= 0:
            continue
        pts = [p for p, _, _ in resample(o["coords"], 200.0)] + [tuple(o["coords"][-1])]
        if any(min_dist(pts, [q for q, _, _ in resample(x["coords"], 200.0)] + [tuple(x["coords"][-1])]) < SAME_ROAD_M
               for _, x in picked):
            continue
        if summary is not None and (after_swaps(summary, fixes, picked + [(k, o)])
                                    - after_swaps(summary, fixes, picked)) < min_gain:
            continue
        picked.append((k, o))
        runs.add(k)
    return picked


def after_swaps(summary, fixes, picked):
    """Rough length-weighted score with the picked swaps in place of their weak runs."""
    tot, mi = summary["score"] * summary["miles"], summary["miles"]
    for k, o in picked:
        f = fixes[k]
        tot += o["score"] * o["drivenMi"] - f["score"] * f["miles"]  # connecting roads count as 0
        mi += o["drivenMi"] + o["connectMi"] - f["miles"]
    return round(tot / mi, 3) if mi > 0 else summary["score"]


def verdict(summary, after, overlap=None):
    """'fine', 'improve', 'consider dropping' or 'keep (no easy fix)', with a reason."""
    if summary["score"] >= FINE_SCORE + 0.1 or (summary["score"] >= FINE_SCORE and summary["weakShare"] <= FINE_WEAK):
        return "fine", "mostly good road"
    if overlap and overlap["share"] >= OVERLAP_DROP:
        return "consider dropping", f"{overlap['share'] * 100:.0f}% on the roads of {overlap['name']}, which scores higher"
    if after < DROP_SCORE and summary["goodShare"] < DROP_GOOD:
        return "consider dropping", "little good road, and the swaps found don't change that"
    if after >= summary["score"] * 1.25 and after - summary["score"] >= 0.03:
        return "improve", f"the swaps lift it from {summary['score']:.2f} to about {after:.2f}"
    return "keep (no easy fix)", "weak parts, but nothing much better nearby"


def need_rank(a):
    """Higher = needs help more: weak miles share and a low score."""
    s = a["summary"]
    return s["weakShare"] * 2 + max(0.0, 0.8 - s["score"])


def audit_route(loop, route, area, trees=None, terrain=None, log=print, max_add_min=None, others=None):
    """`others`: {drive name: PointGrid of its route} for the other drives, so a candidate that's
    already on one is marked, and so overlap with a better drive can be reported by the caller."""
    mode = "stretches" if is_stretch(loop) else "loops"
    secs = score_route(route, area, trees, terrain, mode)
    summary = route_summary(secs)
    runs = weak_runs(secs)
    # a stretch is one road driven both ways: swapping part of it makes it a different stretch
    cands = candidates(area, route["coords"], trees, terrain, mode, log=log) if runs and mode == "loops" else []
    for c in cands:
        c["onDrives"] = [name for name, pts in (others or {}).items() if on_route_share(c["coords"], pts) >= 0.5]
    via_m = via_positions(route["coords"], loop.get("via", []))
    limit = max_add_min if max_add_min is not None else max(15, round(0.3 * (loop.get("loopMin") or 60)))
    fixes = []
    for i, j in runs:
        run_secs = secs[i:j + 1]
        mi = sum(s["miles"] for s in run_secs)
        fixes.append({"from": i, "to": j, "fromMi": round(run_secs[0]["fromM"] / MI, 1),
                      "toMi": round(run_secs[-1]["toM"] / MI, 1), "roads": [s["road"] for s in run_secs],
                      "miles": round(mi, 1),
                      "score": round(sum(s["score"] * s["miles"] for s in run_secs) / max(mi, 0.01), 3),
                      "reasons": sorted({r.split(" (")[0] for s in run_secs for r in s["reasons"]}),
                      "where": via_note(run_secs[0]["fromM"], run_secs[-1]["toM"], via_m),
                      "options": swap_options(run_secs, route["coords"], cands, top=5, max_add_min=limit)})
    picked = pick_swaps(fixes, summary)
    after = after_swaps(summary, fixes, picked)
    return {"id": loop["id"], "name": loop.get("name", loop["id"]), "mode": mode,
            "loopMin": loop.get("loopMin"), "twisty": loop.get("twisty"), "summary": summary,
            "after": after, "sections": secs, "fixes": fixes,
            "swaps": [dict(o, fix=k) for k, o in picked]}


def overlaps(routes, near=ON_ROUTE_M):
    """{id: (other id, share)}: for each drive, the other drive whose roads it shares most."""
    grids = {k: PointGrid(p for p, _, _ in resample(c, 25.0)) for k, c in routes.items()}
    out = {}
    for k, c in routes.items():
        best = max(((o, on_route_share(c, g, near)) for o, g in grids.items() if o != k), key=lambda x: x[1], default=None)
        if best:
            out[k] = best
    return out


def finish(audits, routes, names):
    """Verdicts, once every drive is scored (overlap needs the others' scores)."""
    ov = overlaps(routes)
    score = {a["id"]: a["summary"]["score"] for a in audits}
    for a in audits:
        o = ov.get(a["id"])
        better = None
        if o and o[1] >= OVERLAP_DROP and score.get(o[0], -1) > a["summary"]["score"]:
            better = {"id": o[0], "name": names.get(o[0], o[0]), "share": o[1]}
        a["overlap"] = {"id": o[0], "name": names.get(o[0], o[0]), "share": round(o[1], 2)} if o else None
        a["verdict"], a["why"] = verdict(a["summary"], a["after"], better)
    audits.sort(key=lambda r: -need_rank(r))
    return audits


# ---------------------------------------------------------------- report
def _pct(v):
    return "-" if v is None else f"{v * 100:.0f}%"


def _num(v, f="{:.0f}"):
    return "-" if v is None else f.format(v)


def sec_label(s):
    return s["road"] + (f" (part {s['part']})" if s.get("part") else "")


def swap_line(a, o):
    f = a["fixes"][o["fix"]]
    vias = ", ".join(json.dumps(v) for v in o["viaPoints"])
    notes = []
    if o.get("deadEnd"):
        notes.append("dead end: an out-and-back, mark it `keepOutAndBack`")
    if o.get("onDrives"):
        notes.append("already driven by " + ", ".join(o["onDrives"]))
    return (f"**{' / '.join(o['names'][:2])}** for miles {f['fromMi']}–{f['toMi']} ({', '.join(dict.fromkeys(f['roads']))}, "
            f"score {f['score']:.2f}). Swap scores {o['score']:.2f}: {o['miles']:.1f} mi, {o['degPerMi']:.0f} deg/mi, "
            f"{_pct(o.get('wooded'))} wooded, {_num(o.get('hillsFtPerMi'))} ft/mi; ~{o['addMin']:+d} min"
            + (f" (routed: {o['checkedMin']:+d} min)" if o.get("checkedMin") is not None else "") + ". "
            f"Via {vias} ({f['where']})." + (" " + "; ".join(notes)[:1].upper() + "; ".join(notes)[1:] + "." if notes else ""))


def report_md(audits, skipped=()):
    L = ["# Drive audit: the older drives scored with road discovery", "",
         "Each built route is cut into sections by road (long roads into pieces of up to 2.5 mi) and scored "
         "the way `discover_roads.py` scores an OSM section: curves × (1 + 0.6 wooded + 0.6 hills [1.2 for stretches] "
         "+ 0.15 stops) ÷ 2^(maze + town + built-up), plus a subdivision penalty for residential streets with a turn "
         f"every ~2/3 mile or less. For scale, among the 6,400 OSM sections of 0.5 mi+ round North Texas the top 1% "
         f"score {GOOD}+ and the top 5% {WEAK}+; most score 0. A section is **weak** under {WEAK} and **good** at {GOOD}+. "
         "The drive's score is the average over its miles.", "",
         f"Swap times are rough (straight line × {DETOUR} at {MPH:.0f} mph for the connecting roads, minus the miles "
         "replaced); where a \"routed\" time is given, the loop was routed with and without the swap (OSRM) and that's "
         "the difference. Park roads and dead ends cost more than the rough figure. Build to be sure. Vias are `[lng, lat]` for `loops.json`. "
         "Generated by `python scripts/audit_loops.py`; nothing in `data/loops.json` has been changed.", ""]
    L += ["## Ranking (most in need of help first)", "",
          "| # | Drive | Score | With swaps | Good mi | Weak mi | Verdict |", "|---|---|---|---|---|---|---|"]
    for k, a in enumerate(audits, 1):
        s = a["summary"]
        L.append(f"| {k} | {a['name']} | {s['score']:.2f} | {a['after']:.2f} | {s['goodMi']:.0f} of {s['miles']:.0f} "
                 f"({_pct(s['goodShare'])}) | {s['weakMi']:.0f} ({_pct(s['weakShare'])}) | {a['verdict']} |")
    if skipped:
        L += ["", "Not audited (built from discovery already): " + ", ".join(f"`{x}`" for x in skipped) + "."]
    for a in audits:
        s = a["summary"]
        L += ["", f"## {a['name']} (`{a['id']}`)", "",
              f"Score **{s['score']:.2f}**, {s['miles']:.0f} mi, about {a.get('loopMin') or '?'} min, Curves {a.get('twisty') or '-'}. "
              f"Good {s['goodMi']:.0f} mi ({_pct(s['goodShare'])}), weak {s['weakMi']:.0f} mi ({_pct(s['weakShare'])}). "
              f"**{a['verdict'].capitalize()}**: {a['why']}."]
        if a.get("overlap") and a["overlap"]["share"] >= 0.3 and a["overlap"]["name"] not in a["why"]:
            L[-1] += f" {a['overlap']['share'] * 100:.0f}% of it is on {a['overlap']['name']}'s roads."
        best = sorted(a["sections"], key=lambda x: -x["score"])[:3]
        L += ["", "- Best: " + "; ".join(f"{sec_label(x)} {x['score']:.2f} ({x['miles']:.1f} mi, {x['degPerMi']:.0f} deg/mi, "
                                          f"{_pct(x.get('wooded'))} wooded, {_num(x.get('hillsFtPerMi'))} ft/mi)" for x in best) + "."]
        worst = sorted(a["fixes"], key=lambda f: -(WEAK - f["score"]) * f["miles"])[:4]
        if worst:
            L.append("- Weakest: " + "; ".join(
                f"miles {f['fromMi']}–{f['toMi']} {', '.join(list(dict.fromkeys(f['roads']))[:3])} "
                f"({', '.join(f['reasons']) or 'low score'})" for f in sorted(worst, key=lambda f: f["fromMi"])) + ".")
        if a["swaps"]:
            L.append("- Swap ideas:")
            L += [f"  {k}. " + swap_line(a, o) for k, o in enumerate(a["swaps"], 1)]
        elif a["fixes"] and a["mode"] == "stretches":
            L.append("- Swap ideas: none for a stretch (it's one road; a swap would make it a different stretch).")
        elif a["fixes"]:
            L.append("- Swap ideas: none; no clearly better road within reach of the weak parts.")
        L += ["", "<details><summary>All sections</summary>", "",
              "| Mile | Road | Score | Mi | deg/mi | Wooded | Hills ft/mi | Built | Side st/mi | Off main roads | Turns/mi | Flags |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for x in a["sections"]:
            L.append(f"| {x['fromM'] / MI:.1f} | {sec_label(x)} | {x['score']:.2f}{' ⚠' if x['weak'] else ''} | {x['miles']:.1f} | "
                     f"{x['degPerMi']:.0f} | {_pct(x.get('wooded'))} | {_num(x.get('hillsFtPerMi'))} | {_pct(x.get('builtUp'))} | "
                     f"{_num(x.get('sideStreetsPerMi'))} | {_pct(x.get('streetShare'))} | {x['turnsPerMi']:.1f} | "
                     f"{'; '.join(x['reasons'])} |")
        L += ["", "</details>"]
    return "\n".join(L) + "\n"


MAP_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Drive audit</title>
<link href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css" rel="stylesheet">
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<style>
 html,body{margin:0;height:100%;font:14px/1.35 -apple-system,system-ui,sans-serif;background:#111;color:#eee}
 #wrap{display:flex;height:100%} #map{flex:1} #side{width:360px;overflow:auto;border-left:1px solid #333}
 h1{font-size:15px;margin:12px} p.note{margin:0 12px 8px;color:#aaa;font-size:12px}
 .loop{padding:8px 12px;border-top:1px solid #222;cursor:pointer} .loop:hover,.loop.on{background:#1d2a3a}
 .m{color:#aaa;font-size:12px} .v{font-size:11px;padding:0 5px;border-radius:4px;background:#333}
 .fine{background:#1f4d2b} .improve{background:#4d3b1f} .drop{background:#5a1f1f}
 .maplibregl-popup-content{color:#111;font-size:13px}
 @media (max-width:700px){#wrap{flex-direction:column}#side{width:auto;height:45%}}
</style></head><body><div id="wrap"><div id="map"></div><div id="side">
<h1>Drive audit</h1>
<p class="note">Route sections coloured by score: red weak, yellow middling, green good. Dashed blue: suggested swaps. Tap a drive to zoom to it, a road for details.</p>
<div id="list"></div></div></div>
<script>
const data = __DATA__;
const map = new maplibregl.Map({container: 'map', style: 'https://tiles.openfreemap.org/styles/liberty',
  bounds: __BOUNDS__, fitBoundsOptions: {padding: 20}});
map.on('load', () => {
  map.addSource('s', {type: 'geojson', data: data.sections});
  map.addSource('c', {type: 'geojson', data: data.swaps});
  map.addLayer({id: 'casing', type: 'line', source: 's', paint: {'line-color': '#000', 'line-width': 7, 'line-opacity': 0.5}});
  map.addLayer({id: 'secs', type: 'line', source: 's', layout: {'line-cap': 'round'}, paint: {'line-width': 5,
    'line-color': ['interpolate', ['linear'], ['get', 'score'], 0, '#d0021b', __WEAK__, '#ff8c1a', __GOOD__, '#ffe066', __GOOD__ * 1.6, '#2fa84f']}});
  map.addLayer({id: 'swaps', type: 'line', source: 'c', paint: {'line-width': 4, 'line-color': '#4aa3ff', 'line-dasharray': [2, 1]}});
  for (const id of ['secs', 'swaps']) {
    map.on('click', id, e => { const p = e.features[0].properties;
      new maplibregl.Popup().setLngLat(e.lngLat).setHTML(p.html).addTo(map); });
    map.on('mouseenter', id, () => map.getCanvas().style.cursor = 'pointer');
    map.on('mouseleave', id, () => map.getCanvas().style.cursor = '');
  }
});
const list = document.getElementById('list');
data.loops.forEach(l => {
  const d = document.createElement('div'); d.className = 'loop';
  const cls = l.verdict === 'fine' ? 'fine' : l.verdict === 'consider dropping' ? 'drop' : 'improve';
  d.innerHTML = `${l.name} <span class="v ${cls}">${l.verdict}</span><div class="m">score ${l.score.toFixed(2)} · weak ${l.weakMi} mi · good ${l.goodMi} mi · ${l.swaps} swap idea${l.swaps === 1 ? '' : 's'}</div>`;
  d.onclick = () => { map.fitBounds(l.bounds, {padding: 60});
    document.querySelectorAll('.loop.on').forEach(x => x.classList.remove('on')); d.classList.add('on'); };
  list.appendChild(d);
});
</script></body></html>
"""


def map_data(audits):
    secs, swaps, loops = [], [], []
    xs, ys = [], []
    for a in audits:
        cs = []
        for s in a["sections"]:
            cs += s["coords"]
            html = (f"<b>{a['name']}</b><br>{sec_label(s)}: mile {s['fromM'] / MI:.1f}, {s['miles']} mi<br>"
                    f"score {s['score']:.2f} · {s['degPerMi']:.0f} deg/mi · wooded {_pct(s.get('wooded'))} · "
                    f"hills {_num(s.get('hillsFtPerMi'))} ft/mi · built {_pct(s.get('builtUp'))}"
                    + (f"<br>{'; '.join(s['reasons'])}" if s["reasons"] else ""))
            secs.append({"type": "Feature", "properties": {"score": s["score"], "html": html},
                         "geometry": {"type": "LineString", "coordinates": s["coords"]}})
        n = 0
        for o in a["swaps"]:
            f = a["fixes"][o["fix"]]
            n += 1
            html = (f"<b>Swap idea for {a['name']}</b><br>{' / '.join(o['names'][:2])}: score {o['score']:.2f}, "
                    f"{o['miles']} mi, {o['degPerMi']:.0f} deg/mi<br>replaces miles {f['fromMi']}–{f['toMi']} "
                    f"({', '.join(dict.fromkeys(f['roads']))}), ~{o['addMin']:+d} min")
            swaps.append({"type": "Feature", "properties": {"html": html},
                          "geometry": {"type": "LineString", "coordinates": [[round(x, 5), round(y, 5)] for x, y in o["coords"]]}})
        b = bbox_of(cs)
        xs += [b[0], b[2]]
        ys += [b[1], b[3]]
        s = a["summary"]
        loops.append({"name": a["name"], "verdict": a["verdict"], "score": s["score"], "weakMi": s["weakMi"],
                      "goodMi": s["goodMi"], "swaps": n, "bounds": [[b[0], b[1]], [b[2], b[3]]]})
    return ({"sections": {"type": "FeatureCollection", "features": secs},
             "swaps": {"type": "FeatureCollection", "features": swaps}, "loops": loops},
            [[min(xs), min(ys)], [max(xs), max(ys)]] if xs else [[-98, 32], [-96, 34]])


def report_html(audits):
    data, bounds = map_data(audits)
    return (MAP_HTML.replace("__DATA__", json.dumps(data, separators=(",", ":"))).replace("__BOUNDS__", json.dumps(bounds))
            .replace("__WEAK__", str(WEAK)).replace("__GOOD__", str(GOOD)))


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", help="comma-separated drive ids")
    ap.add_argument("--skip", default="", help="comma-separated drive ids to leave out")
    ap.add_argument("--offline", action="store_true", help="no WorldCover / terrain (wooded, built-up and hills missing)")
    ap.add_argument("--name", default="audit", help="output name in discovery/")
    ap.add_argument("--md", help="write the report here instead of discovery/<name>.md (e.g. docs/drive-audit.md, committed)")
    ap.add_argument("--checked", help="file of routed time changes, one 'drive id|road|minutes' a line "
                    "(e.g. from OSRM), shown beside the rough estimates")
    ap.add_argument("--no-fetch", action="store_true", help="use only Overpass tiles already cached (skip the rest)")
    a = ap.parse_args(argv)

    loops = json.loads(LOOPS_FILE.read_text(encoding="utf-8"))["loops"]
    skip = {x for x in a.skip.split(",") if x}
    only = {x for x in (a.only or "").split(",") if x}
    todo = [lp for lp in loops if lp["id"] not in skip and (not only or lp["id"] in only)
            and (ROUTES_DIR / f"{lp['id']}.json").exists()]
    trees = None if a.offline else D.TreeCover()
    terrain = None if a.offline else D.Terrain()
    names = {lp["id"]: lp.get("name", lp["id"]) for lp in loops}
    routes = {lp["id"]: json.loads((ROUTES_DIR / f"{lp['id']}.json").read_text(encoding="utf-8"))["coords"]
              for lp in loops if (ROUTES_DIR / f"{lp['id']}.json").exists()}
    grids = {k: PointGrid(p for p, _, _ in resample(c, 25.0)) for k, c in routes.items()}
    audits = []
    for lp in todo:
        route = json.loads((ROUTES_DIR / f"{lp['id']}.json").read_text(encoding="utf-8"))
        print(f"{lp['id']}: {route['lengthM'] / MI:.0f} mi", flush=True)
        box = expand(bbox_of(route["coords"]), AREA_MARGIN)
        area = Area(box, fetch=not a.no_fetch)
        if area.missing:
            print(f"  {len(area.missing)} Overpass tiles not cached, skipped")
        if trees or terrain:
            pts = [p for s in area.secs for p, _, _ in resample(s["coords"], 500.0)
                   if box[0] <= s["coords"][0][0] <= box[2] and box[1] <= s["coords"][0][1] <= box[3]]
            pts += [p for p, _, _ in resample(route["coords"], D.SAMPLE_M)]
            try:
                if trees:
                    trees.prefetch([p for p, _, _ in resample(route["coords"], D.SAMPLE_M)])
                    trees.prefetch_around([p for p, _, _ in resample(route["coords"], D.BUILT_STEP_M)])
                if terrain:
                    terrain.prefetch(pts)
            except (RuntimeError, ValueError, OSError) as e:
                print(f"  prefetch: {e}")
        res = audit_route(lp, route, area, trees, terrain,
                          others={names[k]: g for k, g in grids.items() if k != lp["id"]})
        s = res["summary"]
        print(f"  score {s['score']:.2f}, weak {s['weakMi']} mi, good {s['goodMi']} mi, "
              f"{len(res['swaps'])} swaps -> about {res['after']:.2f}", flush=True)
        audits.append(res)
    finish(audits, routes, names)
    if a.checked:
        checked = {}
        for line in Path(a.checked).read_text(encoding="utf-8").splitlines():
            parts = line.rsplit("|", 1)
            if len(parts) == 2 and parts[1].strip().lstrip("+-").isdigit():
                checked[parts[0].strip()] = int(parts[1])
        for r in audits:
            for o in r["swaps"]:
                o["checkedMin"] = checked.get(f"{r['id']}|{o['names'][0]}")
    D.OUT.mkdir(exist_ok=True)
    left_out = [lp["id"] for lp in loops if lp["id"] in skip]
    (Path(a.md) if a.md else D.OUT / f"{a.name}.md").write_text(report_md(audits, left_out), encoding="utf-8", newline="\n")
    (D.OUT / f"{a.name}.html").write_text(report_html(audits), encoding="utf-8", newline="\n")
    slim = [dict(r, sections=[{k: v for k, v in s.items() if k not in ("coords",)} for s in r["sections"]],
                 fixes=[dict(f, options=[{k: v for k, v in o.items() if k not in ("coords", "nodes")} for o in f["options"]])
                        for f in r["fixes"]],
                 swaps=[{k: v for k, v in o.items() if k not in ("coords", "nodes")} for o in r["swaps"]]) for r in audits]
    (D.OUT / f"{a.name}.json").write_text(json.dumps(slim, indent=1), encoding="utf-8", newline="\n")
    print(f"\nWrote {D.OUT / a.name}.md, .html and .json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
