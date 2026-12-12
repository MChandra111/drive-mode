#!/usr/bin/env python3
"""Find the best curvy road sections in an area from OpenStreetMap (Phase 1 of the curve-taste project).

Not part of the automatic build: run it by hand when looking for new roads.

What it does:
  1. Pulls the road network (trunk down to unclassified) for a bounding box from Overpass, in tiles,
     cached under .cache/discover/ so a rerun costs nothing.
  2. Drops unpaved and private roads (residential and service streets are never fetched) and
     splits what's left into sections between junctions.
  3. Scores each section: sequenced bend per mile (the same measure as the 1-5 Curves rating in
     build_loops.py), curvy miles and the longest unbroken curvy run, the share through woods
     (trees alongside, from ESA WorldCover 10 m land cover; OSM landuse=forest / natural=wood if
     that can't be reached) and how hilly it is (climb and descent per mile from
     free terrain tiles, AWS Terrain Tiles / SRTM), plus two town signals: road junctions nearby
     and the built-up share of the land within 3 km (WorldCover again), and interesting stops
     within 1 km (named parks and protected areas, lakes, viewpoints, marinas; OSM, cached per tile).
  4. Ranks them, favouring wooded and hilly roads at similar curviness (the owner's standing
     preference, docs/taste-model.md), with a small nudge for stops nearby, and writes a ranked list, GeoJSON and a map to view.

Usage:
  python scripts/discover_roads.py --bbox=-97.8,33.0,-96.6,33.9
  python scripts/discover_roads.py --bbox=... --for stretches   # hills count extra
  python scripts/discover_roads.py --bbox=... --no-terrain      # skip elevation
  python scripts/discover_roads.py --bbox=... --no-trees        # wooded from OSM woods only

The home location is never used: pick a generous box that covers about an hour's drive
(roughly 1 degree each way of home in North Texas). Output goes to discovery/ (not committed).

Standard library only. Locally, Python HTTPS to Overpass can fail on a certificate: it falls back
to curl.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import math
import re
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_loops import (CAMP_LEG_SHARE, CAMP_NEAR_M, CAMP_QUERY, CAMP_WEIGHT, HIGHWAY_NO, OVERPASS, SEQUENCE_GAP_M, STOP_JUNK_NAME, STOP_RANK, STOP_TAG_FILTERS, TWISTY_STEPS,  # noqa: E402
                         bend_totals, bends, camp_boxes, haversine, line_length, resample, stop_big_enough, stop_kind,
                         stop_label, thin)

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache" / "discover"
OUT = ROOT / "discovery"
UA = "drive-mode-discover/1.0"
# The mail.ru mirror answers in seconds; the main server queues; the others in build_loops are often down.
MIRRORS = ("https://maps.mail.ru/osm/tools/overpass/api/interpreter",) + tuple(OVERPASS)

TILE_DEG = 0.25           # Overpass tile size; tiles snap to this grid so caches are reused across boxes
ROAD_CLASSES = ("trunk", "primary", "secondary", "tertiary", "unclassified")
UNPAVED = {"unpaved", "gravel", "fine_gravel", "dirt", "earth", "ground", "grass", "sand", "mud",
           "compacted", "pebblestone", "rock", "wood", "dirt/sand", "clay", "shells", "unhewn_cobblestone"}
NO_ACCESS = {"private", "no", "customers", "delivery", "agricultural", "forestry", "military"}
MIN_SECTION_MI = 0.5      # shorter sections aren't listed
FRONTAGE = re.compile(r"\b(frontage|service road|access road|interstate)\b", re.I)  # freeway service roads
SAMPLE_M = 50.0           # wooded / elevation samples along each section
TERRAIN_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
TERRAIN_ZOOM = 12         # ~32 m pixels at 33 N
CLIMB_STEP_M = 3.0        # elevation changes smaller than this are noise (hysteresis)
CURVY_RUN_DEG_MI = 50     # a run of bends counts as curvy at this rate (4 on the Curves scale)
WORLDCOVER_URL = ("https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
                  "ESA_WorldCover_10m_2021_v200_{name}_Map.tif")
WORLDCOVER_TREES = 10     # WorldCover class "tree cover"
TREE_RADIUS_M = 30        # look this far around each sample (the road itself is ~1 pixel)
TREE_SIDE_SHARE = 0.3     # a sample is wooded when this much of the land around it is trees
WORLDCOVER_BUILT = 50     # WorldCover class "built-up" (buildings, paved areas)
WORLDCOVER_WATER = 80     # permanent water: left out of the built-up share, so a lake doesn't hide a town
BUILT_RADIUS_M = 3000     # built-up share of the land within this distance of the road (a town signal)
BUILT_CELL_DEG = 0.0025   # built-up is counted on a ~250 m grid, cached, so wide windows stay cheap
BUILT_CELL_SAMPLES = 5    # 5x5 pixels read per cell (every ~50 m)
BUILT_STEP_M = 1000       # one built-up window per this much road

# Ranking weights (hand-tuned starting point; Phase 3 adjusts these from ratings).
W_TWIST, W_RUN = 0.6, 0.4          # curve part: how twisty, how long the curvy run is
TWIST_FULL_DEG_MI = 80             # 5 on the Curves scale
RUN_FULL_MI = 2.0                  # a 2-mile unbroken curvy run is as good as it gets
TRUST_MI = 2.0                     # bend per mile over a shorter section is trusted only in proportion
HILLS_FULL_FT_MI = 200             # climb + descent per mile that counts as properly hilly (flat NTX ~40)
MAZE_FREE_PER_MI = 2.0             # side streets per mile a country road can have without penalty
MAZE_HALF_PER_MI = 4.0             # every this many more per mile halves the score
TOWN_CELL_DEG = 0.01               # ~1 km grid for counting road junctions nearby (a town signal)
TOWN_FREE = 20                     # junctions in the 3x3 km around a road: country roads 0-6, Legacy Dr 30-70
TOWN_HALF = 20                     # every this many more halves the score
BUILT_FREE = 0.08                  # built-up share of the land within 3 km: country 0-6%, Park Road 20 3%
BUILT_HALF = 0.08                  # every this much more halves the score (Ridgmar Blvd 45% -> /40)
W_WOODED = 0.6                     # bonus multiplier at 100% wooded
W_STOPS = 0.15                     # small bonus for interesting stops nearby (parks, lakes...): the drive comes first
STOPS_FULL = 3                     # this many different stops within STOPS_NEAR_M earn the whole bonus
STOPS_NEAR_M = 1000                # a stop counts when the road passes this close (or runs through the park)
STOPS_STEP_M = 250                 # road samples for the stops check
STOPS_SIMPLIFY_M = 50              # stop outlines are cached thinned to this spacing
W_HILLS = {"loops": 0.6, "stretches": 1.2}  # hills count double for stretches (fun both ways)


# ---------------------------------------------------------------- fetching
def fetch_bytes(url: str, data: bytes | None = None, timeout=180, byte_range=None) -> bytes:
    """GET (or POST form data) with urllib; on a network/certificate error, try curl instead.
    `byte_range` (start, end), inclusive, reads just that part of the file (HTTP Range)."""
    headers = {"User-Agent": UA}
    if byte_range:
        headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            if byte_range and r.status != 206:  # server ignored the range: cut it ourselves
                body = body[byte_range[0]:byte_range[1] + 1]
            return body
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read()[:200]!r}") from None
    except (urllib.error.URLError, OSError):
        cmd = ["curl", "-sS", "-f", "--max-time", str(timeout), "-A", UA]
        if byte_range:
            cmd += ["-r", f"{byte_range[0]}-{byte_range[1]}"]
        if data is not None:
            cmd += ["--data-binary", "@-"]
        p = subprocess.run(cmd + [url], input=data, capture_output=True)
        if p.returncode:
            raise RuntimeError(f"curl failed ({p.returncode}): {p.stderr.decode('utf-8', 'replace')[:200]}")
        return p.stdout


def overpass(query: str, log=print) -> dict:
    """Run a query, trying each mirror (twice round) before giving up."""
    body = urllib.parse.urlencode({"data": query}).encode()
    err = None
    for attempt in range(2):
        for base in MIRRORS:
            try:
                data = json.loads(fetch_bytes(base, body))
                if "elements" in data and not data.get("remark", "").lower().startswith("runtime error"):
                    return data
                err = data.get("remark", "no elements")
            except (RuntimeError, ValueError) as e:
                err = e
            log(f"    {base.split('/')[2]}: {str(err)[:100]}")
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"Overpass failed: {err}")


def tiles(bbox, step=TILE_DEG):
    """(w, s, e, n) tiles snapped to a `step` grid covering bbox."""
    w, s, e, n = bbox
    out = []
    y = math.floor(s / step) * step
    while y < n - 1e-9:
        x = math.floor(w / step) * step
        while x < e - 1e-9:
            out.append((round(x, 6), round(y, 6), round(x + step, 6), round(y + step, 6)))
            x += step
        y += step
    return out


def roads_query(t):
    w, s, e, n = t
    return (f'[out:json][timeout:180];way[highway~"^({"|".join(ROAD_CLASSES)})$"]({s},{w},{n},{e});'
            f'out body geom;')


def side_streets_query(t):
    """Nodes where a residential street meets one of our roads: a subdivision collector has
    many, a country road has a few."""
    w, s, e, n = t
    b = f"({s},{w},{n},{e})"
    return (f'[out:json][timeout:180];way[highway~"^({"|".join(ROAD_CLASSES)})$"]{b}->.r;'
            f'way[highway~"^(residential|living_street)$"]{b}->.s;node(w.r)->.rn;node(w.s)->.sn;'
            f'node.rn.sn;out ids;')


def woods_query(t):
    w, s, e, n = t
    b = f"({s},{w},{n},{e})"
    return (f'[out:json][timeout:180];(way[landuse=forest]{b};way[natural=wood]{b};'
            f'relation[landuse=forest]{b};relation[natural=wood]{b};);out body geom;')


def stops_query(t, margin=0.012):
    """Interesting stops (named parks and protected areas, lakes, viewpoints, marinas: the tags the
    builder's stops use) in a tile plus ~1 km round it, so a road at the tile's edge sees them too."""
    w, s, e, n = t
    b = f"({s - margin:.4f},{w - margin:.4f},{n + margin:.4f},{e + margin:.4f})"
    return "[out:json][timeout:180];(" + "".join(f"nwr{f}{b};" for f in STOP_TAG_FILTERS) + ");out geom;"


def camps_query(t, margin=0.006):
    """Campsites and RV parks in a tile plus ~600 m round it."""
    w, s, e, n = t
    return (f"[out:json][timeout:180];{CAMP_QUERY}({s - margin:.4f},{w - margin:.4f},{n + margin:.4f},{e + margin:.4f});out bb;")


def camp_share(sec, boxes, step=SAMPLE_M):
    """Share of a section by campsites (within CAMP_NEAR_M). Numbered highways are through roads: 0.
    A road mostly lined with them counts whole, like the builder's camp_spans."""
    if any(HIGHWAY_NO.match(r.strip()) for n in sec.get("names", []) for r in re.split(r"[();]", n)):
        return 0.0
    c = sec["coords"]
    x0, x1 = min(p[0] for p in c) - 0.006, max(p[0] for p in c) + 0.006
    y0, y1 = min(p[1] for p in c) - 0.006, max(p[1] for p in c) + 0.006
    close = [b for b in boxes if b[0] <= x1 and b[2] >= x0 and b[1] <= y1 and b[3] >= y0]
    if not close:
        return 0.0
    pts = [p for p, _, _ in resample(c, step)]
    on = sum(any(haversine(p, (min(max(p[0], w), e), min(max(p[1], s), n))) <= CAMP_NEAR_M for w, s, e, n in close) for p in pts)
    share = on / len(pts)
    return 1.0 if share >= CAMP_LEG_SHARE else share


def compact_stops(data):
    """Overpass stop features -> what the stops check needs, small enough to cache (Lake Texoma's
    outline alone is 45k points): kind, name, outlines thinned to ~50 m, and park rings for 'inside'."""
    out = []
    for el in data["elements"]:
        t = el.get("tags", {})
        kind = stop_kind(t)
        if not kind:
            continue
        if el["type"] == "node":
            lines = [[(el["lon"], el["lat"])]]
        elif el["type"] == "way":
            lines = [[(p["lon"], p["lat"]) for p in el.get("geometry", []) if p]]
        else:
            lines = [[(p["lon"], p["lat"]) for p in m["geometry"] if p] for m in el.get("members", [])
                     if m.get("type") == "way" and m.get("geometry")]
        lines = [l for l in lines if l]
        if not lines:
            continue
        xs, ys = [p[0] for l in lines for p in l], [p[1] for l in lines for p in l]
        bb = (min(xs), min(ys), max(xs), max(ys))
        if not stop_big_enough(kind, None if el["type"] == "node" else bb):
            continue
        r5 = lambda line: [[round(x, 5), round(y, 5)] for x, y in thin(line, STOPS_SIMPLIFY_M)]
        rings = []
        if kind == "park" and el["type"] != "node":
            rings = [[[r5(r) for r in o], [r5(r) for r in i]] for o, i, _ in woods_polygons([el])]
        out.append({"id": f"{el['type'][0]}{el['id']}", "kind": kind, "name": stop_label(kind, t),
                    "lines": [r5(l) for l in lines], "rings": rings})
    return {"elements": out}


def cached_tile(kind, t, query, refresh=False, log=print, compact=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{kind}_{t[0]}_{t[1]}_{t[2]}_{t[3]}.json"
    if f.exists() and not refresh:
        return json.loads(f.read_text(encoding="utf-8"))
    log(f"  fetching {kind} {t}", flush=True)
    data = overpass(query)
    if compact:
        data = compact(data)
    f.write_text(json.dumps(data), encoding="utf-8")
    return data


# ---------------------------------------------------------------- road network
def drivable(tags: dict) -> bool:
    """Paved, public, and a road class worth driving (residential/service are never fetched)."""
    if tags.get("highway") not in ROAD_CLASSES:
        return False
    if tags.get("surface", "").lower() in UNPAVED or tags.get("tracktype", "grade1") != "grade1":
        return False
    for k in ("access", "motor_vehicle", "vehicle", "motorcar"):
        if tags.get(k, "").lower() in NO_ACCESS:
            return False
    if tags.get("area") == "yes" or tags.get("frontage_road") == "yes" or FRONTAGE.search(tags.get("name", "")):
        return False
    return True


def road_label(tags):
    name, ref = tags.get("name", ""), tags.get("ref", "")
    if name and ref and ref not in name:
        return f"{name} ({ref})"
    return name or ref or tags.get("highway", "road")


def split_sections(ways):
    """Ways (dicts with id, nodes, geometry, tags) -> road sections between junctions.

    A junction is any node where the kept roads don't simply carry on: three or more road
    segments meet, or a road ends. Ways that only split for a tag change (degree-2 nodes) are
    joined back up. Each section: {"coords": [[lng, lat]...], "nodes": [...], "names": [...],
    "classes": [...], "ways": [...]}."""
    seen, coord, adj, edge_way = set(), {}, {}, {}
    for w in ways:
        if w["id"] in seen or not drivable(w.get("tags", {})):
            continue
        seen.add(w["id"])
        nodes, geom = w["nodes"], w["geometry"]
        for nid, g in zip(nodes, geom):
            if g:
                coord[nid] = [g["lon"], g["lat"]]
        for a, b in zip(nodes, nodes[1:]):
            if a == b or a not in coord or b not in coord:
                continue
            key = (min(a, b), max(a, b))
            if key in edge_way:
                continue
            edge_way[key] = w
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)

    def junction(n):
        return len(adj[n]) != 2

    used, out = set(), []

    def walk(start, nxt):
        path, prev, cur = [start], start, nxt
        used.add((min(start, nxt), max(start, nxt)))
        while True:
            path.append(cur)
            if junction(cur) or cur == start:
                break
            a, b = adj[cur]
            step = b if a == prev else a
            key = (min(cur, step), max(cur, step))
            if key in used:
                break
            used.add(key)
            prev, cur = cur, step
        ws = []
        for a, b in zip(path, path[1:]):
            w = edge_way[(min(a, b), max(a, b))]
            if not ws or ws[-1] is not w:
                ws.append(w)
        names = []
        for w in ws:
            lbl = road_label(w.get("tags", {}))
            if lbl not in names:
                names.append(lbl)
        named = any(w.get("tags", {}).get("name") or w.get("tags", {}).get("ref") for w in ws)
        return {"coords": [coord[n] for n in path], "nodes": path, "names": names, "named": named,
                "classes": sorted({w["tags"]["highway"] for w in ws}), "ways": [w["id"] for w in ws]}

    for n in sorted(adj):
        if junction(n):
            for m in adj[n]:
                if (min(n, m), max(n, m)) not in used:
                    out.append(walk(n, m))
    for n in sorted(adj):  # closed rings with no junction at all
        for m in adj[n]:
            if (min(n, m), max(n, m)) not in used:
                out.append(walk(n, m))
    return out


def junction_grid(secs, cell=TOWN_CELL_DEG):
    """Count section ends (road junctions) per grid cell."""
    grid, seen = {}, set()
    for s in secs:
        for n, c in ((s["nodes"][0], s["coords"][0]), (s["nodes"][-1], s["coords"][-1])):
            if n not in seen:
                seen.add(n)
                k = (math.floor(c[0] / cell), math.floor(c[1] / cell))
                grid[k] = grid.get(k, 0) + 1
    return grid


def town_density(coords, grid, cell=TOWN_CELL_DEG, step=200.0):
    """Average number of road junctions in the 3x3 cells around points along the road: high in
    towns and cities (a grid of arterials), low out in the country."""
    pts = [p for p, _, _ in resample(coords, step)]
    tot = 0
    for p in pts:
        gx, gy = math.floor(p[0] / cell), math.floor(p[1] / cell)
        tot += sum(grid.get((gx + i, gy + j), 0) for i in (-1, 0, 1) for j in (-1, 0, 1))
    return tot / len(pts) if pts else 0.0


# ---------------------------------------------------------------- woods
def _join_rings(lines):
    """Join open member ways end to end into closed rings."""
    rings, open_ = [], [list(l) for l in lines if len(l) >= 2]
    while open_:
        r = open_.pop()
        changed = True
        while r[0] != r[-1] and changed:
            changed = False
            for i, l in enumerate(open_):
                if l[0] == r[-1]:
                    r += l[1:]
                elif l[-1] == r[-1]:
                    r += l[::-1][1:]
                elif l[-1] == r[0]:
                    r = l + r[1:]
                elif l[0] == r[0]:
                    r = l[::-1] + r[1:]
                else:
                    continue
                open_.pop(i)
                changed = True
                break
        if len(r) >= 4:
            rings.append(r)
    return rings


def woods_polygons(elements):
    """Overpass forest/wood elements -> [(outer_rings, inner_rings, bbox)], rings as [(lng, lat)]."""
    polys, seen = [], set()
    for el in elements:
        if (el["type"], el["id"]) in seen:
            continue
        seen.add((el["type"], el["id"]))
        if el["type"] == "way":
            g = [(p["lon"], p["lat"]) for p in el.get("geometry", []) if p]
            if len(g) >= 4 and g[0] == g[-1]:
                polys.append(([g], []))
        elif el["type"] == "relation":
            outer, inner = [], []
            for m in el.get("members", []):
                if m.get("type") != "way" or not m.get("geometry"):
                    continue
                g = [(p["lon"], p["lat"]) for p in m["geometry"] if p]
                (inner if m.get("role") == "inner" else outer).append(g)
            o = _join_rings(outer)
            if o:
                polys.append((o, _join_rings(inner)))
    out = []
    for o, i in polys:
        xs = [p[0] for r in o for p in r]
        ys = [p[1] for r in o for p in r]
        out.append((o, i, (min(xs), min(ys), max(xs), max(ys))))
    return out


def in_ring(pt, ring):
    x, y = pt
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


class WoodsIndex:
    """Grid index over wood polygons for fast point-in-woods checks."""
    CELL = 0.02

    def __init__(self, polys):
        self.polys, self.grid = polys, {}
        for k, (_, _, (x0, y0, x1, y1)) in enumerate(polys):
            for gx in range(int(math.floor(x0 / self.CELL)), int(math.floor(x1 / self.CELL)) + 1):
                for gy in range(int(math.floor(y0 / self.CELL)), int(math.floor(y1 / self.CELL)) + 1):
                    self.grid.setdefault((gx, gy), []).append(k)

    def which(self, pt):
        """Indexes of the polygons that contain pt."""
        for k in self.grid.get((int(math.floor(pt[0] / self.CELL)), int(math.floor(pt[1] / self.CELL))), ()):
            outer, inner, (x0, y0, x1, y1) = self.polys[k]
            if x0 <= pt[0] <= x1 and y0 <= pt[1] <= y1:
                if any(in_ring(pt, r) for r in outer) and not any(in_ring(pt, r) for r in inner):
                    yield k

    def contains(self, pt):
        return next(self.which(pt), None) is not None


class StopsIndex:
    """Which stops (compact_stops entries) lie within STOPS_NEAR_M of a point, or contain it (parks)."""
    CELL = 0.012  # ~1.1 km north-south, ~1.1 km east-west at 33 N: the 3x3 cells round a point cover 1 km

    def __init__(self, stops):
        self.stops, self.segs, seen = [], {}, set()
        for st in stops:
            if st["id"] in seen or (st["kind"] in ("park", "lake") and STOP_JUNK_NAME.search(st["name"])):
                continue  # (names are re-checked so a cache from an older filter still obeys the current one)
            seen.add(st["id"])
            k = len(self.stops)
            self.stops.append(st)
            for line in st["lines"]:
                pairs = zip(line, line[1:]) if len(line) > 1 else [(line[0], line[0])]
                for a, b in pairs:
                    for cell in self._cells(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])):
                        self.segs.setdefault(cell, []).append((k, a, b))
        self.parks = WoodsIndex([(o, i, (min(p[0] for r in o for p in r), min(p[1] for r in o for p in r),
                                         max(p[0] for r in o for p in r), max(p[1] for r in o for p in r)))
                                 for st in self.stops for o, i in st["rings"]])
        self.park_of = [k for k, st in enumerate(self.stops) for _ in st["rings"]]

    def _cells(self, x0, y0, x1, y1):
        c = self.CELL
        return [(gx, gy) for gx in range(math.floor(x0 / c), math.floor(x1 / c) + 1)
                for gy in range(math.floor(y0 / c), math.floor(y1 / c) + 1)]

    def near(self, pt, found, radius_m=STOPS_NEAR_M):
        """Add to `found` the index of every stop within radius_m of pt (skipping ones already found)."""
        x, y = pt
        kx, ky = 111320 * math.cos(math.radians(y)), 110540
        gx, gy = math.floor(x / self.CELL), math.floor(y / self.CELL)
        r2 = radius_m * radius_m
        for cx in (gx - 1, gx, gx + 1):
            for cy in (gy - 1, gy, gy + 1):
                for k, a, b in self.segs.get((cx, cy), ()):
                    if k in found:
                        continue
                    ax, ay, bx, by = (a[0] - x) * kx, (a[1] - y) * ky, (b[0] - x) * kx, (b[1] - y) * ky
                    dx, dy = bx - ax, by - ay
                    L = dx * dx + dy * dy
                    u = 0.0 if L == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L))
                    px, py = ax + u * dx, ay + u * dy
                    if px * px + py * py <= r2:
                        found.add(k)
        for j in self.parks.which(pt):
            found.add(self.park_of[j])


def stops_near(coords, index, step=STOPS_STEP_M):
    """Names of the different stops along a section, best kinds first."""
    found = set()
    for p, _, _ in resample(coords, step):
        index.near(p, found)
    names = {}
    for k in found:
        st = index.stops[k]
        name = st["name"].split(" - ")[0].strip() if st["kind"] == "park" else st["name"]  # park units: one park
        names.setdefault(name.lower(), (STOP_RANK[st["kind"]], name))
    return [n for _, n in sorted(names.values())]


def wooded_share(coords, index, step=SAMPLE_M):
    pts = [p for p, _, _ in resample(coords, step)]
    return sum(index.contains(p) for p in pts) / len(pts) if pts else 0.0


# ---------------------------------------------------------------- tree cover (ESA WorldCover)
def worldcover_name(lng, lat):
    """WorldCover's 3x3 degree file that holds a point, named by its south-west corner: N33W099."""
    la, lo = math.floor(lat / 3) * 3, math.floor(lng / 3) * 3
    return f"{'N' if la >= 0 else 'S'}{abs(la):02d}{'E' if lo >= 0 else 'W'}{abs(lo):03d}"


_TIFF_TYPES = {1: "B", 2: "B", 3: "H", 4: "I", 7: "B", 12: "d", 16: "Q"}


def tiff_index(head: bytes, read=None):
    """The first image of a tiled, single-band 8-bit GeoTIFF (a COG's full-resolution layer):
    {"w", "h", "tw", "th", "compression", "predictor", "offsets", "counts", "x0", "y0", "dx", "dy"}.
    `head` is the start of the file; `read(offset, length)` fetches anything the tag arrays need
    beyond it. Classic TIFF only (not BigTIFF), which is what WorldCover uses."""
    bo = {b"II": "<", b"MM": ">"}.get(head[:2])
    if not bo or struct.unpack(bo + "H", head[2:4])[0] != 42:
        raise ValueError("not a classic TIFF")

    def get(off, n):
        if off + n <= len(head):
            return head[off:off + n]
        if read is None:
            raise ValueError("TIFF header runs past the bytes given")
        return read(off, n)

    ifd = struct.unpack(bo + "I", head[4:8])[0]
    n = struct.unpack(bo + "H", get(ifd, 2))[0]
    tags = {}
    for k in range(n):
        tag, typ, cnt = struct.unpack(bo + "HHI", get(ifd + 2 + 12 * k, 8))
        fmt = _TIFF_TYPES.get(typ)
        if fmt is None:
            continue
        size = struct.calcsize(fmt) * cnt
        raw = get(ifd + 10 + 12 * k, 4)
        data = raw[:size] if size <= 4 else get(struct.unpack(bo + "I", raw)[0], size)
        tags[tag] = struct.unpack(f"{bo}{cnt}{fmt}", data) if typ != 2 else data
    need = (256, 257, 322, 323, 324, 325, 33550, 33922)
    if any(t not in tags for t in need):
        raise ValueError("not a tiled GeoTIFF")
    if tags.get(258, (8,))[0] != 8 or tags.get(277, (1,))[0] != 1:
        raise ValueError("expected one 8-bit band")
    sx, sy, _ = tags[33550]
    _, _, _, x0, y0, _ = tags[33922][:6]
    return {"w": tags[256][0], "h": tags[257][0], "tw": tags[322][0], "th": tags[323][0],
            "compression": tags.get(259, (1,))[0], "predictor": tags.get(317, (1,))[0],
            "offsets": list(tags[324]), "counts": list(tags[325]), "x0": x0, "y0": y0, "dx": sx, "dy": sy}


def decode_tiff_tile(data: bytes, info) -> bytes:
    """One compressed tile -> tw*th bytes of class values (0 where the file has no tile)."""
    size = info["tw"] * info["th"]
    if not data:
        return bytes(size)
    if info["compression"] in (8, 32946):     # Deflate
        out = zlib.decompress(data)
    elif info["compression"] == 1:
        out = data
    else:
        raise ValueError(f"unsupported TIFF compression {info['compression']}")
    if info["predictor"] == 2:                # horizontal differencing
        b, tw = bytearray(out), info["tw"]
        for r in range(0, len(b), tw):
            for i in range(r + 1, r + tw):
                b[i] = (b[i] + b[i - 1]) & 255
        out = bytes(b)
    return out[:size].ljust(size, b"\0")


class TreeCover:
    """Tree cover along roads from ESA WorldCover 2021 (10 m land cover, free, on AWS S3 as
    Cloud-Optimised GeoTIFFs). Only the 1024x1024 pixel tiles the roads pass through are read
    (HTTP range requests, ~70 kB each), and they're cached under .cache/discover/worldcover/."""
    MEM_TILES = 96            # decoded tiles kept in memory (1 MB each)

    def __init__(self, fetch=fetch_bytes, log=print, cache=CACHE, url=WORLDCOVER_URL):
        self.fetch, self.log, self.url = fetch, log, url
        self.dir, self.files, self.tiles = Path(cache) / "worldcover", {}, OrderedDict()
        self.cells = {}           # (ix, iy) BUILT_CELL_DEG cell -> (built-up pixels, land pixels)

    def _read(self, name, off, length):
        return self.fetch(self.url.format(name=name), byte_range=(off, off + length - 1))

    def _info(self, name):
        if name not in self.files:
            f = self.dir / name / "index.json"
            if f.exists():
                info = json.loads(f.read_text(encoding="utf-8"))
            else:
                head = self._read(name, 0, 65536)
                info = tiff_index(head, lambda off, n: self._read(name, off, n))
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(info), encoding="utf-8")
            self.files[name] = info
        return self.files[name]

    def _raw_path(self, name, k):
        return self.dir / name / f"{k}.deflate"

    def _get_raw(self, name, k):
        f = self._raw_path(name, k)
        if not f.exists():
            info = self._info(name)
            off, n = info["offsets"][k], info["counts"][k]
            data = self._read(name, off, n) if n else b""
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
        return f.read_bytes()

    def _tile(self, name, k):
        key = (name, k)
        if key in self.tiles:
            self.tiles.move_to_end(key)
        else:
            self.tiles[key] = decode_tiff_tile(self._get_raw(name, k), self._info(name))
            if len(self.tiles) > self.MEM_TILES:
                self.tiles.popitem(last=False)
        return self.tiles[key]

    def _locate(self, lng, lat):
        """(file name, info, column, row) of the pixel under a point."""
        name = worldcover_name(lng, lat)
        info = self._info(name)
        return name, info, int((lng - info["x0"]) / info["dx"]), int((info["y0"] - lat) / info["dy"])

    def tiles_for(self, points):
        """{(file, tile index)} the points' pixels fall in."""
        out = set()
        for lng, lat in points:
            name, info, c, r = self._locate(lng, lat)
            if 0 <= c < info["w"] and 0 <= r < info["h"]:
                out.add((name, (r // info["th"]) * math.ceil(info["w"] / info["tw"]) + c // info["tw"]))
        return out

    def prefetch(self, points, workers=8):
        need = sorted(self.tiles_for(points))
        missing = [t for t in need if not self._raw_path(*t).exists()]
        if missing:
            self.log(f"  fetching {len(missing)} tree-cover tiles (of {len(need)})")
            with cf.ThreadPoolExecutor(workers) as ex:
                list(ex.map(lambda t: self._get_raw(*t), missing))

    def pixel(self, name, info, c, r):
        if not (0 <= c < info["w"] and 0 <= r < info["h"]):
            return 0
        across = math.ceil(info["w"] / info["tw"])
        t = self._tile(name, (r // info["th"]) * across + c // info["tw"])
        return t[(r % info["th"]) * info["tw"] + c % info["tw"]]

    def share(self, lng, lat, radius_m=TREE_RADIUS_M):
        """Share of the land within `radius_m` of a point (a square) that is tree cover, or None
        where the map has no data."""
        name, info, c, r = self._locate(lng, lat)
        ry = max(1, round(radius_m / (info["dy"] * 110574)))
        rx = max(1, round(radius_m / (info["dx"] * 111320 * math.cos(math.radians(lat)))))
        trees = land = 0
        for j in range(r - ry, r + ry + 1):
            for i in range(c - rx, c + rx + 1):
                v = self.pixel(name, info, i, j)
                if v:
                    land += 1
                    trees += v == WORLDCOVER_TREES
        return trees / land if land else None

    def built_cell(self, ix, iy):
        """(built-up pixels, land pixels) read in one BUILT_CELL_DEG cell, water and no-data left out."""
        key = (ix, iy)
        if key not in self.cells:
            n, built, land = BUILT_CELL_SAMPLES, 0, 0
            for a in range(n):
                for b in range(n):
                    lng = (ix + (a + 0.5) / n) * BUILT_CELL_DEG
                    lat = (iy + (b + 0.5) / n) * BUILT_CELL_DEG
                    name, info, c, r = self._locate(lng, lat)
                    v = self.pixel(name, info, c, r)
                    if v and v != WORLDCOVER_WATER:
                        land += 1
                        built += v == WORLDCOVER_BUILT
            self.cells[key] = (built, land)
        return self.cells[key]

    def built_share(self, lng, lat, radius_m=BUILT_RADIUS_M):
        """Share of the land (not water) within `radius_m` of a point (a square) that is built-up,
        or None where the map has no data. Wide on purpose: a leafy lakeside street in town reads
        as trees right beside the road, but the town shows a few km out."""
        ry = radius_m / 110574 / BUILT_CELL_DEG
        rx = radius_m / (111320 * math.cos(math.radians(lat))) / BUILT_CELL_DEG
        cx, cy = lng / BUILT_CELL_DEG, lat / BUILT_CELL_DEG
        built = land = 0
        for iy in range(math.floor(cy - ry), math.floor(cy + ry) + 1):
            for ix in range(math.floor(cx - rx), math.floor(cx + rx) + 1):
                b, n = self.built_cell(ix, iy)
                built, land = built + b, land + n
        return built / land if land else None

    def prefetch_around(self, points, radius_m=BUILT_RADIUS_M):
        """Fetch the tiles the built-up windows around `points` reach (a window is smaller than a
        tile, so its corners and edge midpoints find them all)."""
        offsets = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
        self.prefetch([(lng + dx * radius_m / (111320 * math.cos(math.radians(lat))), lat + dy * radius_m / 110574)
                       for lng, lat in points for dx, dy in offsets])


def built_up_share(coords, cover, step=BUILT_STEP_M):
    """Mean built-up share of the land around the road (BUILT_RADIUS_M windows every `step` m)."""
    vals = [cover.built_share(*p) for p, _, _ in resample(coords, step)]
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else 0.0


def tree_cover_share(coords, cover, step=SAMPLE_M, min_share=TREE_SIDE_SHARE):
    """Share of the road with trees alongside: 50 m samples where at least `min_share` of the
    land within TREE_RADIUS_M is tree cover (a belt of trees on one side is enough)."""
    vals = [cover.share(*p) for p, _, _ in resample(coords, step)]
    vals = [v for v in vals if v is not None]
    return sum(v >= min_share for v in vals) / len(vals) if vals else 0.0


# ---------------------------------------------------------------- terrain
def decode_png(data: bytes):
    """8-bit RGB/RGBA PNG -> (width, height, rows of bytes, bytes per pixel). Standard library only."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, w = 8, [], None
    while pos < len(data):
        n, typ = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + n]
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
            if depth != 8 or ctype not in (2, 6) or interlace:
                raise ValueError(f"unsupported PNG (depth {depth}, colour type {ctype})")
            bpp = 3 if ctype == 2 else 4
        elif typ == b"IDAT":
            idat.append(chunk)
        elif typ == b"IEND":
            break
        pos += 12 + n
    raw, stride, rows, prev = zlib.decompress(b"".join(idat)), w * bpp, [], bytearray(w * bpp)
    for r in range(h):
        f, line = raw[r * (stride + 1)], bytearray(raw[r * (stride + 1) + 1:(r + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b, c = prev[i], prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line)
        prev = line
    return w, h, rows, bpp


def tile_xy(lng, lat, z):
    """Fractional slippy-map tile coordinates."""
    n = 2 ** z
    x = (lng + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


class Terrain:
    """Elevation in metres from Terrarium-encoded tiles (cached on disk and in memory)."""

    def __init__(self, zoom=TERRAIN_ZOOM, fetch=fetch_bytes, log=print, cache=CACHE):
        self.z, self.fetch, self.log, self.cache, self.tiles = zoom, fetch, log, Path(cache), {}

    def _path(self, x, y):
        return self.cache / "terrain" / str(self.z) / f"{x}_{y}.png"

    def _load(self, x, y):
        if (x, y) not in self.tiles:
            f = self._path(x, y)
            if not f.exists():
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(self.fetch(TERRAIN_URL.format(z=self.z, x=x, y=y)))
            w, h, rows, bpp = decode_png(f.read_bytes())
            self.tiles[(x, y)] = (w, rows, bpp)
        return self.tiles[(x, y)]

    def prefetch(self, points, workers=8):
        need = sorted({(int(tx), int(ty)) for tx, ty in (tile_xy(p[0], p[1], self.z) for p in points)})
        missing = [t for t in need if not self._path(*t).exists()]
        if missing:
            self.log(f"  fetching {len(missing)} terrain tiles")

            def get(t):
                self._path(*t).parent.mkdir(parents=True, exist_ok=True)
                self._path(*t).write_bytes(self.fetch(TERRAIN_URL.format(z=self.z, x=t[0], y=t[1])))
            with cf.ThreadPoolExecutor(workers) as ex:
                list(ex.map(get, missing))

    def _px(self, X, Y):
        """Elevation at global pixel (X, Y)."""
        x, y = X // 256, Y // 256
        w, rows, bpp = self._load(x, y)
        r, i = rows[Y % 256], (X % 256) * bpp
        return r[i] * 256 + r[i + 1] + r[i + 2] / 256 - 32768

    def elevation(self, lng, lat):
        tx, ty = tile_xy(lng, lat, self.z)
        X, Y = tx * 256 - 0.5, ty * 256 - 0.5
        x0, y0 = int(math.floor(X)), int(math.floor(Y))
        fx, fy = X - x0, Y - y0
        e00, e10 = self._px(x0, y0), self._px(x0 + 1, y0)
        e01, e11 = self._px(x0, y0 + 1), self._px(x0 + 1, y0 + 1)
        return (e00 * (1 - fx) + e10 * fx) * (1 - fy) + (e01 * (1 - fx) + e11 * fx) * fy


def climb(elevations, step=CLIMB_STEP_M):
    """Total climb and descent (metres) along a profile, ignoring wiggles under `step` (hysteresis)."""
    if not elevations:
        return 0.0, 0.0
    up = down = 0.0
    ref = elevations[0]
    for e in elevations[1:]:
        if e - ref >= step:
            up, ref = up + e - ref, e
        elif ref - e >= step:
            down, ref = down + ref - e, e
    return up, down


# ---------------------------------------------------------------- scoring
def curvy_runs(coords, gap=SEQUENCE_GAP_M, min_rate=CURVY_RUN_DEG_MI):
    """Unbroken runs of bends (each within `gap` m of the next) that turn at least `min_rate`
    degrees per mile over their length: [(start_m, end_m, degrees)]."""
    bs, _ = bends(coords)
    runs, cur = [], None
    for b in bs:
        if cur and b[0] - cur[1] <= gap:
            cur = [cur[0], b[1], cur[2] + b[2]]
        else:
            if cur:
                runs.append(tuple(cur))
            cur = list(b)
    if cur:
        runs.append(tuple(cur))
    out = []
    for a, z, deg in runs:
        mi = max(z - a, gap) / 1609.344  # a single tight cluster still counts over a short distance
        if deg / mi >= min_rate and len([b for b in bs if a <= b[0] and b[1] <= z]) >= 2:
            out.append((a, z, deg))
    return out


def curves_rating(deg_per_mile):
    return 1 + sum(deg_per_mile >= t for t in TWISTY_STEPS)


def score_section(sec, woods=None, terrain=None, side_nodes=None, town_grid=None, trees=None, stops=None, camps=None):
    """Add measures to a section dict: miles, degPerMi, curves (1-5), curvyMi, longestRunMi,
    wooded (0-1: share with trees alongside from `trees`, a TreeCover, else share in OSM `woods`),
    hillsFtPerMi, reliefFt, sideStreetsPerMi (residential streets joining it: a maze signal),
    townJunctions (road junctions nearby: a town signal), builtUp (0-1: built-up share of the land
    within BUILT_RADIUS_M, from `trees`: the other town signal), stops (names of parks, lakes, viewpoints
    and marinas within STOPS_NEAR_M, from `stops`, a StopsIndex), campRoad (0-1: share on a campground road,
    from `camps`, the campsites' boxes)."""
    c = sec["coords"]
    m = line_length(c)
    deg, miles = bend_totals(c)
    runs = curvy_runs(c)
    sec["miles"] = round(m / 1609.344, 2)
    sec["degPerMi"] = round(deg / miles, 1) if miles else 0.0
    sec["curves"] = curves_rating(sec["degPerMi"])
    sec["curvyMi"] = round(sum(z - a for a, z, _ in runs) / 1609.344, 2)
    sec["longestRunMi"] = round(max((z - a for a, z, _ in runs), default=0) / 1609.344, 2)
    if trees:
        sec["wooded"] = round(tree_cover_share(c, trees), 2)
        sec["builtUp"] = round(built_up_share(c, trees), 3)
    else:
        sec["wooded"] = round(wooded_share(c, woods), 2) if woods else None
        sec["builtUp"] = None
    sec["sideStreetsPerMi"] = None
    sec["townJunctions"] = round(town_density(c, town_grid), 1) if town_grid is not None else None
    if side_nodes is not None and m > 0:
        sec["sideStreetsPerMi"] = round(sum(n in side_nodes for n in sec.get("nodes", [])) / (m / 1609.344), 1)
    sec["stops"] = stops_near(c, stops) if stops is not None else None
    sec["campRoad"] = round(camp_share(sec, camps), 2) if camps is not None else None
    sec["hillsFtPerMi"] = sec["reliefFt"] = None
    if terrain and m > 0:
        els = [terrain.elevation(*p) for p, _, _ in resample(c, SAMPLE_M)]
        up, down = climb(els)
        sec["hillsFtPerMi"] = round((up + down) * 3.28084 / (m / 1609.344), 1)
        sec["reliefFt"] = round((max(els) - min(els)) * 3.28084)
    return sec


def rank_score(sec, mode="loops"):
    """How good a section looks before any ratings: the curve part, boosted for woods and hills.
    Multiplicative, so a straight road through trees still ranks low, but at similar curviness the
    wooded, hilly one wins. A short section's bend per mile counts less: half a mile of bends
    between two junctions isn't a drive. Lots of residential side streets (a subdivision collector
    like Argyle's Copper Canyon streets) divide the score: 1x up to MAZE_FREE_PER_MI, then halved
    for every MAZE_HALF_PER_MI more. Town roads are divided the same way, on two signals: many road
    junctions nearby, and built-up land within a few km (which catches leafy lakeside streets in
    town that have few junctions because the lake fills half the map). Interesting stops nearby (a state
    park, a lake, a viewpoint) add a small bonus, well below woods and hills: the drive comes first. A campground
    road's curves count CAMP_WEIGHT as much (slow, with tents, RVs and park traffic) and it gets no stops bonus."""
    twist = min(sec["degPerMi"] / TWIST_FULL_DEG_MI, 1.5) * min(sec["miles"] / TRUST_MI, 1.0)
    run = min(sec["longestRunMi"] / RUN_FULL_MI, 1.0)
    camp = sec.get("campRoad") or 0.0
    curve = (W_TWIST * twist + W_RUN * run) * (1 - (1 - CAMP_WEIGHT) * camp)
    wooded = sec.get("wooded") or 0.0
    hills = min((sec.get("hillsFtPerMi") or 0.0) / HILLS_FULL_FT_MI, 1.0)
    maze = max(0.0, (sec.get("sideStreetsPerMi") or 0.0) - MAZE_FREE_PER_MI) / MAZE_HALF_PER_MI
    town = max(0.0, (sec.get("townJunctions") or 0.0) - TOWN_FREE) / TOWN_HALF
    town += max(0.0, (sec.get("builtUp") or 0.0) - BUILT_FREE) / BUILT_HALF
    stops = min(len(sec.get("stops") or ()) / STOPS_FULL, 1.0) * (1 - camp)
    return round(curve * (1 + W_WOODED * wooded + W_HILLS[mode] * hills + W_STOPS * stops) / 2 ** (maze + town), 3)


# ---------------------------------------------------------------- output
def to_geojson(secs):
    feats = []
    for i, s in enumerate(secs, 1):
        props = {k: v for k, v in s.items() if k not in ("coords", "nodes", "ways")}
        props["rank"] = i
        props["name"] = " / ".join(s["names"][:3])
        props["osmWays"] = s.get("ways", [])  # so a rating of this section can name its OSM ways
        feats.append({"type": "Feature", "properties": props,
                      "geometry": {"type": "LineString", "coordinates": [[round(x, 6), round(y, 6)] for x, y in s["coords"]]}})
    return {"type": "FeatureCollection", "features": feats}


def text_table(secs, n=40):
    lines = [f"{'#':>3}  {'score':>5}  {'mi':>5}  {'deg/mi':>6}  {'curvy mi':>8}  {'run mi':>6}  "
             f"{'wooded':>6}  {'hills ft/mi':>11}  {'side st/mi':>10}  {'built':>5}  {'stops':>5}  road",
             "-" * 126]
    for i, s in enumerate(secs[:n], 1):
        wd = "-" if s["wooded"] is None else f"{s['wooded'] * 100:.0f}%"
        ss = "-" if s.get("sideStreetsPerMi") is None else f"{s['sideStreetsPerMi']:.0f}"
        hl = "-" if s["hillsFtPerMi"] is None else f"{s['hillsFtPerMi']:.0f}"
        bu = "-" if s.get("builtUp") is None else f"{s['builtUp'] * 100:.0f}%"
        st = "-" if s.get("stops") is None else str(len(s["stops"]))
        near = f"  near: {', '.join(s['stops'][:4])}" if s.get("stops") else ""
        lat, lng = s["coords"][len(s["coords"]) // 2][1], s["coords"][len(s["coords"]) // 2][0]
        lines.append(f"{i:>3}  {s['score']:>5.2f}  {s['miles']:>5.1f}  {s['degPerMi']:>6.0f}  {s['curvyMi']:>8.1f}  "
                     f"{s['longestRunMi']:>6.1f}  {wd:>6}  {hl:>11}  {ss:>10}  {bu:>5}  {st:>5}  {' / '.join(s['names'][:2])}  "
                     f"[{lat:.4f}, {lng:.4f}]{near}")
    return "\n".join(lines)


MAP_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Road discovery: __TITLE__</title>
<link href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css" rel="stylesheet">
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<style>
 html,body{margin:0;height:100%;font:14px/1.35 -apple-system,system-ui,sans-serif;background:#111;color:#eee}
 #wrap{display:flex;height:100%} #map{flex:1} #side{width:340px;overflow:auto;border-left:1px solid #333}
 h1{font-size:15px;margin:12px} p.note{margin:0 12px 8px;color:#aaa;font-size:12px}
 ol{margin:0;padding:0 0 20px 0;list-style:none} li{padding:8px 12px;border-top:1px solid #222;cursor:pointer}
 li:hover,li.on{background:#1d2a3a} .n{color:#8ab4f8;font-weight:600} .m{color:#aaa;font-size:12px}
 .chip{display:inline-block;padding:0 5px;border-radius:4px;margin-right:4px;font-size:11px;background:#333}
 .w{background:#1f4d2b} .h{background:#4d3b1f} .s{background:#1f3b4d}
 .maplibregl-popup-content{color:#111;font-size:13px}
 @media (max-width:700px){#wrap{flex-direction:column}#side{width:auto;height:45%}}
</style></head><body><div id="wrap"><div id="map"></div><div id="side">
<h1>Best road sections: __TITLE__</h1>
<p class="note">Colour: score (yellow → red is better). Tap a road or a row for details. Wooded = share of the road with trees alongside (ESA WorldCover 10 m); hills = climb + descent per mile; side streets = residential streets joining per mile (high = subdivision); built = built-up share of the land within 3 km (high = town); stops = named parks, lakes, viewpoints and marinas within 1 km (a small bonus).</p>
<ol id="list"></ol></div></div>
<script>
const data = __DATA__;
const max = Math.max(...data.features.map(f => f.properties.score), 0.01);
const map = new maplibregl.Map({container: 'map', style: 'https://tiles.openfreemap.org/styles/liberty',
  bounds: __BOUNDS__, fitBoundsOptions: {padding: 20}});
const fmt = p => `<b>#${p.rank} ${p.name}</b><br>${p.miles} mi · ${p.degPerMi} deg/mi · Curves ${p.curves}/5<br>`
  + `curvy ${p.curvyMi} mi, longest run ${p.longestRunMi} mi<br>`
  + `wooded ${p.wooded == null ? '–' : Math.round(p.wooded * 100) + '%'} · hills ${p.hillsFtPerMi == null ? '–' : Math.round(p.hillsFtPerMi) + ' ft/mi'}`
  + ` (relief ${p.reliefFt == null ? '–' : p.reliefFt + ' ft'})<br>`
  + `side streets ${p.sideStreetsPerMi == null ? '–' : p.sideStreetsPerMi + '/mi'} · junctions nearby ${p.townJunctions ?? '–'} · built ${p.builtUp == null ? '–' : Math.round(p.builtUp * 100) + '%'} · score ${p.score}`
  + (p.stops && p.stops.length ? `<br>stops nearby: ${p.stops.join(', ')}` : '');
map.on('load', () => {
  map.addSource('s', {type: 'geojson', data});
  map.addLayer({id: 'casing', type: 'line', source: 's', paint: {'line-color': '#000', 'line-width': 7, 'line-opacity': 0.5}});
  map.addLayer({id: 'roads', type: 'line', source: 's', layout: {'line-cap': 'round'}, paint: {
    'line-width': ['interpolate', ['linear'], ['get', 'score'], 0, 2, max, 6],
    'line-color': ['interpolate', ['linear'], ['get', 'score'], 0, '#ffe066', max * 0.5, '#ff8c1a', max, '#d0021b']}});
  map.on('click', 'roads', e => show(e.features[0].properties, e.lngLat));
  map.on('mouseenter', 'roads', () => map.getCanvas().style.cursor = 'pointer');
  map.on('mouseleave', 'roads', () => map.getCanvas().style.cursor = '');
});
let popup;
function show(p, at) { popup && popup.remove(); popup = new maplibregl.Popup().setLngLat(at).setHTML(fmt(p)).addTo(map); }
const list = document.getElementById('list');
data.features.slice(0, 150).forEach(f => {
  const p = f.properties, li = document.createElement('li');
  li.innerHTML = `<span class="n">#${p.rank}</span> ${p.name}<div class="m">${p.miles} mi · ${p.degPerMi} deg/mi · run ${p.longestRunMi} mi `
    + (p.wooded >= 0.3 ? `<span class="chip w">wooded ${Math.round(p.wooded * 100)}%</span>` : '')
    + (p.hillsFtPerMi >= 60 ? `<span class="chip h">hills ${Math.round(p.hillsFtPerMi)}</span>` : '')
    + (p.stops && p.stops.length ? `<span class="chip s">${p.stops.length} stop${p.stops.length > 1 ? 's' : ''}</span>` : '') + `</div>`;
  li.onclick = () => {
    const c = f.geometry.coordinates, b = c.reduce((b, x) => b.extend(x), new maplibregl.LngLatBounds(c[0], c[0]));
    map.fitBounds(b, {padding: 80, maxZoom: 14}); show(p, c[Math.floor(c.length / 2)]);
    document.querySelectorAll('li.on').forEach(x => x.classList.remove('on')); li.classList.add('on');
  };
  list.appendChild(li);
});
</script></body></html>
"""


def map_html(geo, bbox, title):
    w, s, e, n = bbox
    return (MAP_HTML.replace("__TITLE__", title).replace("__BOUNDS__", json.dumps([[w, s], [e, n]]))
            .replace("__DATA__", json.dumps(geo, separators=(",", ":"))))


# ---------------------------------------------------------------- main
def parse_bbox(s):
    w, s_, e, n = (float(v) for v in s.split(","))
    if not (w < e and s_ < n):
        raise argparse.ArgumentTypeError("bbox is west,south,east,north")
    if (e - w) * (n - s_) > 16:
        raise argparse.ArgumentTypeError("that box is too big for Overpass; keep it under ~4x4 degrees")
    return w, s_, e, n


def in_bbox(sec, bbox):
    lng, lat = sec["coords"][len(sec["coords"]) // 2]
    return bbox[0] <= lng <= bbox[2] and bbox[1] <= lat <= bbox[3]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bbox", type=parse_bbox, required=True, help="west,south,east,north in degrees; write it as --bbox=-97.8,33.0,... (the minus sign)")
    ap.add_argument("--for", dest="mode", choices=sorted(W_HILLS), default="loops",
                    help="'stretches' weights hills double (a hill is fun both ways)")
    ap.add_argument("--name", default="discovery", help="output file name (in discovery/)")
    ap.add_argument("--top", type=int, default=40, help="how many sections to print")
    ap.add_argument("--map-top", type=int, default=400, help="how many sections to draw on the map (the GeoJSON has all)")
    ap.add_argument("--min-mi", type=float, default=MIN_SECTION_MI)
    ap.add_argument("--no-terrain", action="store_true", help="skip elevation (no hills score)")
    ap.add_argument("--no-trees", action="store_true", help="skip WorldCover tree cover (wooded from OSM woods)")
    ap.add_argument("--no-woods", action="store_true", help="skip the OSM woods query (the fallback)")
    ap.add_argument("--no-stops", action="store_true", help="skip interesting stops (parks, lakes, viewpoints)")
    ap.add_argument("--refresh", action="store_true", help="ignore the Overpass cache")
    a = ap.parse_args(argv)

    ts = tiles(a.bbox)
    print(f"{len(ts)} tiles of {TILE_DEG} deg")
    ways, side_nodes = {}, set()
    for t in ts:
        for el in cached_tile("roads", t, roads_query(t), a.refresh)["elements"]:
            if el["type"] == "way":
                ways[el["id"]] = el
        side_nodes |= {el["id"] for el in cached_tile("sidestreets", t, side_streets_query(t), a.refresh)["elements"]}
    secs = split_sections(list(ways.values()))
    town_grid = junction_grid(secs)
    secs = [s for s in secs if in_bbox(s, a.bbox)]
    secs = [s for s in secs if s["named"] and line_length(s["coords"]) >= a.min_mi * 1609.344]
    print(f"{len(ways)} road ways -> {len(secs)} named sections of {a.min_mi}+ mi")

    trees = woods = None
    if not a.no_trees:
        trees = TreeCover()
        try:
            trees.prefetch([p for s in secs for p, _, _ in resample(s["coords"], SAMPLE_M)])
            trees.prefetch_around([p for s in secs for p, _, _ in resample(s["coords"], BUILT_STEP_M)])
        except (RuntimeError, ValueError, OSError) as e:
            print(f"  no tree cover ({e}); wooded from OSM woods instead")
            trees = None
    if trees is None and not a.no_woods:
        wood_els = [el for t in ts for el in cached_tile("woods", t, woods_query(t), a.refresh)["elements"]]
        woods = WoodsIndex(woods_polygons(wood_els)) if wood_els else None
        if woods:
            print(f"{len(woods.polys)} wood/forest areas")
    stops = None
    if not a.no_stops:
        stops = StopsIndex([el for t in ts for el in
                            cached_tile("stops", t, stops_query(t), a.refresh, compact=compact_stops)["elements"]])
        print(f"{len(stops.stops)} interesting stops (parks, lakes, viewpoints, marinas)")
    camps = None
    if not a.no_stops:
        camps = camp_boxes([el for t in ts for el in cached_tile("camps", t, camps_query(t), a.refresh)["elements"]])
        print(f"{len(camps)} campsites and RV parks")
    terrain = None
    if not a.no_terrain:
        terrain = Terrain()
        try:
            terrain.prefetch([p for s in secs for p, _, _ in resample(s["coords"], 500)] +
                             [s["coords"][-1] for s in secs])
        except RuntimeError as e:
            print(f"  no terrain ({e}); ranking without hills")
            terrain = None
    for k, s in enumerate(secs):
        try:
            score_section(s, woods, terrain, side_nodes, town_grid, trees, stops, camps)
        except (RuntimeError, ValueError, OSError) as e:  # a terrain or tree-cover tile we couldn't get
            print(f"  section {k}: no terrain/trees ({e})")
            score_section(s, woods, None, side_nodes, town_grid, None, stops, camps)
        s["score"] = rank_score(s, a.mode)
    secs.sort(key=lambda s: -s["score"])

    OUT.mkdir(exist_ok=True)
    geo = to_geojson(secs)
    title = f"{a.name} ({a.mode})"
    (OUT / f"{a.name}.geojson").write_text(json.dumps(geo), encoding="utf-8", newline="\n")
    (OUT / f"{a.name}.html").write_text(map_html(dict(geo, features=geo["features"][:a.map_top]), a.bbox, title), encoding="utf-8", newline="\n")
    table = text_table(secs, a.top)
    (OUT / f"{a.name}.txt").write_text(table + "\n", encoding="utf-8", newline="\n")
    print(table)
    print(f"\nWrote {OUT / a.name}.html (map), .geojson and .txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
