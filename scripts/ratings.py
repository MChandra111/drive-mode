#!/usr/bin/env python3
"""Section ratings: the owner's training data for the curve-taste model (Phase 2, docs/taste-model.md).

Ratings live in data/ratings.json. Each one covers a section of road, not a whole loop. After a drive
the owner tells Claude how the roads were, and Claude adds the entries with this script:

  # a section of a built route, by mile range or by road name (from the route's turn list)
  python scripts/ratings.py add --route loop-argyle --miles 8-10 --score 2 \\
      --why "subdivision maze, stop signs" --tags residential,stop-signs
  python scripts/ratings.py add --route stretch-fm455 --rev --road "FM 455" --score 5 --why "..."
  # a discovered section that isn't in a route yet (discovery/<name>.geojson, by rank or OSM way id)
  python scripts/ratings.py add --discovery discovery/discovery.geojson --rank 3 --score 4 --why "..."
  # ratings tapped in the app after a drive ("Rate the roads" -> Share), as a file
  python scripts/ratings.py import drive-mode-ratings-2026-12-14.json [--dry-run]
  python scripts/ratings.py check     # validate the file (also run by the unit tests)
  python scripts/ratings.py list      # one line per rating

`add` fills in the section's coordinates (so a rating survives a rebuild that moves the metres),
the route's buildKey, and the section's features: bend per mile, Curves 1-5, the longest curvy
run (always, from the coordinates), wooded share, built-up share and hills (from ESA WorldCover
and terrain tiles, the same code as discover_roads.py; skipped with --offline or if unreachable),
and side streets / town junctions copied from a matching section in discovery/*.geojson if
there is one. Use --dry-run to see the entry without saving it.

Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_loops import haversine, is_stretch, line_length, point_along, resample  # noqa: E402
import discover_roads as D  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RATINGS_FILE = ROOT / "data" / "ratings.json"
LOOPS_FILE = ROOT / "data" / "loops.json"
ROUTES_DIR = ROOT / "data" / "routes"
DISCOVERY_DIR = ROOT / "discovery"
MI = 1609.344
MATCH_M = 30.0        # a discovered section matches a rated one when this close...
MATCH_SHARE = 0.8     # ...along this much of its length
FEATURE_KEYS = ("miles", "degPerMi", "curves", "curvyMi", "longestRunMi", "wooded", "builtUp",
                "hillsFtPerMi", "reliefFt", "sideStreetsPerMi", "townJunctions")
ENTRY_KEYS = {"id", "date", "source", "route", "direction", "fromM", "toM", "buildKey", "road",
              "coords", "osmWays", "score", "why", "tags", "features", "featuresFrom"}
TAG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SCHEMA_NOTE = ("Section ratings, the curve-taste model's training data (docs/taste-model.md). "
               "Written by scripts/ratings.py; see its docstring and the schema in docs/taste-model.md.")


# ---------------------------------------------------------------- file
def empty_doc():
    return {"version": 1, "note": SCHEMA_NOTE, "ratings": []}


def load(path=RATINGS_FILE):
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else empty_doc()


def dumps(doc):
    """indent=1 like loops.json, but each coordinate list on one line so the diff stays small."""
    held = {}

    def hold(entry):
        e = dict(entry)
        if "coords" in e:
            key = f"@@coords{len(held)}@@"
            held[key] = json.dumps(e["coords"], separators=(",", ":"))
            e["coords"] = key
        return e
    out = json.dumps(dict(doc, ratings=[hold(r) for r in doc["ratings"]]), indent=1, ensure_ascii=False)
    for key, val in held.items():
        out = out.replace(f'"{key}"', val)
    return out + "\n"


def save(doc, path=RATINGS_FILE):
    Path(path).write_text(dumps(doc), encoding="utf-8", newline="\n")


def next_id(doc, date):
    n = sum(r.get("id", "").startswith(date + "#") for r in doc["ratings"])
    return f"{date}#{n + 1}"


# ---------------------------------------------------------------- routes
def loops_by_id(loops_file=LOOPS_FILE):
    return {lp["id"]: lp for lp in json.loads(Path(loops_file).read_text(encoding="utf-8"))["loops"]}


def load_route(route_id, rev=False, routes_dir=ROUTES_DIR):
    return json.loads((Path(routes_dir) / f"{route_id}{'-rev' if rev else ''}.json").read_text(encoding="utf-8"))


def parse_miles(s):
    """'8-10' or '8.5-10.2' -> (fromM, toM)."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s*", s)
    if not m or float(m.group(1)) >= float(m.group(2)):
        raise ValueError(f"miles should look like 8-10 (from-to along the route), got {s!r}")
    return round(float(m.group(1)) * MI), round(float(m.group(2)) * MI)


DIRS = {"N", "S", "E", "W", "NORTH", "SOUTH", "EAST", "WEST"}


def norm_road(name):
    """'W FM 455', 'FM-455' and 'fm 455 e' -> 'FM 455'."""
    words = re.sub(r"[-/]", " ", name.upper()).split()
    while words and words[0] in DIRS and len(words) > 2:
        words.pop(0)
    while words and words[-1] in DIRS and len(words) > 2:
        words.pop()
    return " ".join(words)


def road_spans(route_doc, road):
    """Where the route is on `road`, from its turn list: [(fromM, toM, street)], adjacent turns merged.
    A turn's road runs from that turn to the next one. A road matches by street name or route
    number ('FM 455' matches 'W White St' signed FM-455)."""
    want = norm_road(road)
    instr = route_doc["instructions"]
    spans = []
    for i, ins in enumerate(instr):
        names = [ins.get("street", "")] + list(ins.get("roads", []))
        if not any(n and norm_road(n) == want for n in names):
            continue
        a = ins["d"]
        z = instr[i + 1]["d"] if i + 1 < len(instr) else route_doc["lengthM"]
        if z <= a:
            continue
        if spans and spans[-1][1] == a:
            spans[-1] = (spans[-1][0], z, spans[-1][2])
        else:
            spans.append((a, z, ins.get("street") or road))
    return spans


def section_coords(coords, a, z):
    """The route between a and z metres, with exact end points, rounded to ~1 m."""
    pts, run = [point_along(coords, a)], 0.0
    for p, q in zip(coords, coords[1:]):
        run += haversine(p, q)
        if a < run < z:
            pts.append(q)
    pts.append(point_along(coords, z))
    return [[round(x, 5), round(y, 5)] for x, y in pts]


# ---------------------------------------------------------------- features
def match_discovery(coords, features, near=MATCH_M, share=MATCH_SHARE):
    """Discovered sections (GeoJSON features) that lie along `coords`: those with at least `share`
    of their 50 m samples within `near` m of the rated line. Returns [(feature, overlap metres)]."""
    line = [p for p, _, _ in resample(coords, 20.0)]
    if not line:
        return []
    pad = 0.001
    w, e = min(p[0] for p in line) - pad, max(p[0] for p in line) + pad
    s, n = min(p[1] for p in line) - pad, max(p[1] for p in line) + pad
    out = []
    for f in features:
        fc = f["geometry"]["coordinates"]
        if not any(w <= x <= e and s <= y <= n for x, y in fc):
            continue
        samples = [p for p, _, _ in resample(fc, 50.0)]
        hits = sum(min(haversine(p, q) for q in line) <= near for p in samples)
        if samples and hits / len(samples) >= share:
            out.append((f, line_length(fc)))
    return out


def discovery_features(paths=None):
    paths = paths if paths is not None else sorted(DISCOVERY_DIR.glob("*.geojson"))
    feats = []
    for p in paths:
        feats += json.loads(Path(p).read_text(encoding="utf-8"))["features"]
    return feats


def features_for(coords, trees=None, terrain=None, discovered=()):
    """Feature dict for a rated line, plus where each part came from.
    Geometry measures always; wooded / built-up from `trees` (a discover_roads.TreeCover) and hills
    from `terrain` when given; anything still missing (side streets, town junctions, or all of it
    offline) is a length-weighted average over matching discovered sections."""
    sec = D.score_section({"coords": coords}, trees=trees, terrain=terrain)
    feats = {k: sec.get(k) for k in FEATURE_KEYS}
    src = ["route"] + (["worldcover"] if trees else []) + (["terrain"] if terrain else [])
    matches = match_discovery(coords, discovered) if discovered else []
    ways = []
    if matches:
        filled = False
        for k in ("wooded", "builtUp", "hillsFtPerMi", "reliefFt", "sideStreetsPerMi", "townJunctions"):
            vals = [(f["properties"].get(k), m) for f, m in matches if f["properties"].get(k) is not None]
            if feats.get(k) is None and vals:
                avg = sum(v * m for v, m in vals) / sum(m for _, m in vals)
                feats[k] = round(avg) if k == "reliefFt" else round(avg, 3 if k == "builtUp" else 2 if k == "wooded" else 1)
                filled = True
        for f, _ in matches:
            ways += [w for w in f["properties"].get("osmWays", []) if w not in ways]
        if filled:
            src.append("discovery")
    return feats, src, ways


def online_sources(coords, log=print):
    """TreeCover and Terrain with the tiles this line needs, or None for any that can't be reached."""
    pts = [p for p, _, _ in resample(coords, D.SAMPLE_M)]
    trees = terrain = None
    try:
        trees = D.TreeCover(log=log)
        trees.prefetch(pts)
        trees.prefetch_around([p for p, _, _ in resample(coords, D.BUILT_STEP_M)])
    except (RuntimeError, ValueError, OSError) as e:
        log(f"  no tree cover ({e})")
        trees = None
    try:
        terrain = D.Terrain(log=log)
        terrain.prefetch(pts)
    except (RuntimeError, ValueError, OSError) as e:
        log(f"  no terrain ({e})")
        terrain = None
    return trees, terrain


# ---------------------------------------------------------------- entries
def route_entry(route_id, *, score, why, tags=(), date, rev=False, miles=None, road=None, nth=None,
                loops=None, routes_dir=ROUTES_DIR, sources=None, discovered=()):
    """A route rating. `sources(coords)` -> (TreeCover or None, Terrain or None), for the online
    features; leave it out to work offline."""
    loops = loops if loops is not None else loops_by_id()
    if route_id not in loops:
        raise ValueError(f"no route {route_id!r} in loops.json")
    lp = loops[route_id]
    if rev and not is_stretch(lp):
        raise ValueError(f"{route_id} is a loop: only stretches have a reverse direction")
    rd = load_route(route_id, rev, routes_dir)
    if (miles is None) == (road is None):
        raise ValueError("give a mile range or a road name (one of them)")
    road_name = None
    if miles is not None:
        a, z = parse_miles(miles) if isinstance(miles, str) else miles
    else:
        spans = road_spans(rd, road)
        if not spans:
            raise ValueError(f"the route's turn list never has {road!r}")
        if len(spans) > 1 and nth is None:
            raise ValueError(f"{road!r} comes up {len(spans)} times: "
                             + ", ".join(f"#{i} mi {s[0] / MI:.1f}-{s[1] / MI:.1f}" for i, s in enumerate(spans, 1))
                             + "; pick one with --nth or use --miles")
        a, z, _ = spans[(nth or 1) - 1]
        road_name = road
    if z > rd["lengthM"] + 1:
        raise ValueError(f"{route_id} is only {rd['lengthM'] / MI:.1f} mi long")
    a, z = max(0, int(a)), min(int(z), rd["lengthM"])
    coords = section_coords(rd["coords"], a, z)
    trees, terrain = sources(coords) if sources else (None, None)
    feats, src, ways = features_for(coords, trees, terrain, discovered)
    e = {"date": date, "source": "route", "route": route_id}
    if is_stretch(lp):
        e["direction"] = "rev" if rev else "fwd"
    e.update({"fromM": a, "toM": z, "buildKey": lp.get("buildKey")})
    if road_name:
        e["road"] = road_name
    e["coords"] = coords
    if ways:
        e["osmWays"] = ways
    e.update({"score": score, "why": why, "tags": list(tags), "features": feats, "featuresFrom": src})
    return e


def discovery_entry(path, *, score, why, tags=(), date, rank=None, way=None):
    feats = json.loads(Path(path).read_text(encoding="utf-8"))["features"]
    if (rank is None) == (way is None):
        raise ValueError("give a rank or an OSM way id (one of them)")
    if rank is not None:
        hit = [f for f in feats if f["properties"].get("rank") == rank]
    else:
        hit = [f for f in feats if way in f["properties"].get("osmWays", [])]
    if not hit:
        raise ValueError(f"no section with {'rank ' + str(rank) if rank is not None else 'way ' + str(way)} in {path}")
    f = hit[0]
    p = f["properties"]
    if not p.get("osmWays"):
        raise ValueError(f"{path} has no OSM way ids: rerun discover_roads.py to refresh it")
    coords = [[round(x, 5), round(y, 5)] for x, y in f["geometry"]["coordinates"]]
    return {"date": date, "source": "discovery", "road": p.get("name"), "coords": coords,
            "osmWays": p["osmWays"], "score": score, "why": why, "tags": list(tags),
            "features": {k: p.get(k) for k in FEATURE_KEYS}, "featuresFrom": ["discovery"]}


def add(doc, entry):
    entry = {"id": next_id(doc, entry["date"]), **entry}
    doc["ratings"].append(entry)
    return entry


# ---------------------------------------------------------------- import from the app
EXPORT_KIND = "drive-mode-ratings"  # js/ratings.js exportDoc()
APP_KEYS = {"date", "route", "direction", "fromM", "toM", "buildKey", "road", "score", "why", "tags", "coords"}


def same_section(a, b):
    return (a.get("source") == "route" and a.get("date") == b.get("date") and a.get("route") == b.get("route")
            and a.get("direction") == b.get("direction") and a.get("fromM") == b.get("fromM") and a.get("toM") == b.get("toM"))


def check_app_rating(r, loops):
    """Problems with one rating from the app's export (a list; empty means fine)."""
    errs = []
    extra = set(r) - APP_KEYS
    if extra:
        errs.append(f"unknown fields {sorted(extra)}")
    if not isinstance(r.get("date"), str) or not DATE_RE.match(r["date"]):
        errs.append("date should be YYYY-MM-DD")
    lp = loops.get(r.get("route"))
    if lp is None:
        errs.append(f"no route {r.get('route')!r} in loops.json")
    elif is_stretch(lp) and r.get("direction") not in ("fwd", "rev"):
        errs.append("a stretch rating needs direction fwd or rev")
    elif not is_stretch(lp) and r.get("direction") is not None:
        errs.append("a loop has no direction")
    if not (isinstance(r.get("fromM"), int) and isinstance(r.get("toM"), int) and 0 <= r["fromM"] < r["toM"]):
        errs.append("fromM/toM should be whole metres, fromM < toM")
    if r.get("score") not in (1, 2, 3, 4, 5) or isinstance(r.get("score"), bool):
        errs.append("score should be a whole number 1-5")
    if not isinstance(r.get("why", ""), str):
        errs.append("why should be text")
    tags = r.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) and TAG_RE.match(t) for t in tags):
        errs.append("tags should be a list of lower-case-words")
    c = r.get("coords")
    if c is not None and not (isinstance(c, list) and len(c) >= 2 and all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p) for p in c)):
        errs.append("coords should be 2+ [lng, lat] points")
    return errs


def app_entry(r, *, loops, routes_dir=ROUTES_DIR, sources=None, discovered=()):
    """A data/ratings.json entry for one rating from the app. If the route hasn't been rebuilt since
    (same buildKey), the section comes from the route file as built; if it has, from the coordinates
    the app saved (fromM/toM and the old buildKey are kept, so `check` flags it)."""
    lp = loops[r["route"]]
    common = dict(score=r["score"], why=r.get("why", "").strip(), tags=r.get("tags", []), date=r["date"])
    if r.get("buildKey") == lp.get("buildKey") or not r.get("coords"):
        e = route_entry(r["route"], rev=r.get("direction") == "rev", miles=(r["fromM"], r["toM"]), loops=loops,
                        routes_dir=routes_dir, sources=sources, discovered=discovered, **common)
    else:
        coords = [[round(x, 5), round(y, 5)] for x, y in r["coords"]]
        trees, terrain = sources(coords) if sources else (None, None)
        feats, src, ways = features_for(coords, trees, terrain, discovered)
        e = {"date": r["date"], "source": "route", "route": r["route"]}
        if is_stretch(lp):
            e["direction"] = r["direction"]
        e.update({"fromM": r["fromM"], "toM": r["toM"], "buildKey": r.get("buildKey"), "coords": coords})
        if ways:
            e["osmWays"] = ways
        e.update({"score": common["score"], "why": common["why"], "tags": list(common["tags"]),
                  "features": feats, "featuresFrom": src})
    if r.get("road"):
        e["road"] = r["road"]
    return {k: e[k] for k in ENTRY_ORDER if k in e}  # same field order as `add`


ENTRY_ORDER = ("date", "source", "route", "direction", "fromM", "toM", "buildKey", "road", "coords",
               "osmWays", "score", "why", "tags", "features", "featuresFrom")


def import_export(doc, export, *, loops=None, routes_dir=ROUTES_DIR, sources=None, discovered=()):
    """Merge the app's exported ratings into `doc`. A rating of a section already in the file (same
    day, route, direction and metres) updates its score, why and tags; an identical one is skipped.
    Returns (added, updated, problems): entries, entries, ["rating N: ..."]."""
    if not isinstance(export, dict) or export.get("kind") != EXPORT_KIND or not isinstance(export.get("ratings"), list):
        raise ValueError("not a Drive Mode ratings file (from the app's Rate the roads -> Share)")
    if export.get("version") != 1:
        raise ValueError(f"ratings file version {export.get('version')!r}; this script reads version 1")
    loops = loops if loops is not None else loops_by_id()
    added, updated, problems = [], [], []
    for i, r in enumerate(export["ratings"], 1):
        errs = check_app_rating(r, loops) if isinstance(r, dict) else ["not an object"]
        if errs:
            problems.append(f"rating {i}: " + "; ".join(errs))
            continue
        old = next((x for x in doc["ratings"] if same_section(x, r)), None)
        if old is not None:
            new = {"score": r["score"], "why": r.get("why", "").strip(), "tags": list(r.get("tags", []))}
            if all(old.get(k) == v for k, v in new.items()):
                continue
            old.update(new)
            updated.append(old)
            continue
        try:
            e = app_entry(r, loops=loops, routes_dir=routes_dir, sources=sources, discovered=discovered)
        except (ValueError, FileNotFoundError) as ex:
            problems.append(f"rating {i}: {ex}")
            continue
        added.append(add(doc, e))
    return added, updated, problems


# ---------------------------------------------------------------- validation
def validate(doc, loops=None, routes_dir=ROUTES_DIR):
    """(errors, warnings). Errors break the schema; warnings are worth a look (e.g. a route was
    rebuilt since the rating, so fromM/toM may have moved: the coordinates still hold)."""
    errs, warns = [], []
    if doc.get("version") != 1:
        errs.append("version should be 1")
    if not isinstance(doc.get("ratings"), list):
        return errs + ["ratings should be a list"], warns
    loops = loops if loops is not None else loops_by_id()
    seen = set()
    for i, r in enumerate(doc["ratings"]):
        at = f"rating {r.get('id', i)}"
        extra = set(r) - ENTRY_KEYS
        if extra:
            errs.append(f"{at}: unknown fields {sorted(extra)}")
        if not r.get("id") or r["id"] in seen:
            errs.append(f"{at}: missing or repeated id")
        seen.add(r.get("id"))
        if not isinstance(r.get("date"), str) or not DATE_RE.match(r["date"]):
            errs.append(f"{at}: date should be YYYY-MM-DD")
        if r.get("score") not in (1, 2, 3, 4, 5) or isinstance(r.get("score"), bool):
            errs.append(f"{at}: score should be a whole number 1-5")
        if not isinstance(r.get("why"), str):
            errs.append(f"{at}: why should be text (can be empty)")
        tags = r.get("tags")
        if not isinstance(tags, list) or not all(isinstance(t, str) and TAG_RE.match(t) for t in tags):
            errs.append(f"{at}: tags should be a list of lower-case-words")
        c = r.get("coords")
        if not (isinstance(c, list) and len(c) >= 2 and all(
                isinstance(p, list) and len(p) == 2 and -180 <= p[0] <= 180 and -90 <= p[1] <= 90 for p in c)):
            errs.append(f"{at}: coords should be 2+ [lng, lat] points")
        if not isinstance(r.get("features"), dict):
            errs.append(f"{at}: features should be an object")
        ways = r.get("osmWays")
        if ways is not None and not (isinstance(ways, list) and all(isinstance(w, int) for w in ways)):
            errs.append(f"{at}: osmWays should be a list of OSM way ids")
        src = r.get("source")
        if src == "route":
            lp = loops.get(r.get("route"))
            if lp is None:
                errs.append(f"{at}: no route {r.get('route')!r} in loops.json")
                continue
            if not (isinstance(r.get("fromM"), int) and isinstance(r.get("toM"), int) and 0 <= r["fromM"] < r["toM"]):
                errs.append(f"{at}: fromM/toM should be whole metres, fromM < toM")
            d = r.get("direction")
            if is_stretch(lp) and d not in ("fwd", "rev"):
                errs.append(f"{at}: a stretch rating needs direction fwd or rev")
            if not is_stretch(lp) and d is not None:
                errs.append(f"{at}: a loop has no direction")
            if r.get("buildKey") != lp.get("buildKey"):
                warns.append(f"{at}: {r['route']} was rebuilt since (buildKey {r.get('buildKey')} -> "
                             f"{lp.get('buildKey')}); fromM/toM may be off, coords still hold")
            try:
                length = load_route(r["route"], d == "rev", routes_dir)["lengthM"]
                if isinstance(r.get("toM"), int) and r["toM"] > length + 1:
                    warns.append(f"{at}: toM is past the end of the route ({length} m) as built now")
            except FileNotFoundError:
                warns.append(f"{at}: {r['route']} has no built route file")
        elif src == "discovery":
            if not ways:
                errs.append(f"{at}: a discovery rating needs osmWays")
            for k in ("route", "direction", "fromM", "toM", "buildKey"):
                if k in r:
                    errs.append(f"{at}: {k} is only for route ratings")
        else:
            errs.append(f"{at}: source should be 'route' or 'discovery'")
    return errs, warns


# ---------------------------------------------------------------- cli
def summary(r):
    where = r.get("route", "discovered")
    if r.get("direction") == "rev":
        where += " (rev)"
    span = f" mi {r['fromM'] / MI:.1f}-{r['toM'] / MI:.1f}" if "fromM" in r else ""
    f = r.get("features", {})
    road = f" {r['road']}" if r.get("road") else ""
    wd = "-" if f.get("wooded") is None else f"{f['wooded'] * 100:.0f}%"
    hl = "-" if f.get("hillsFtPerMi") is None else f"{f['hillsFtPerMi']:.0f}"
    return (f"{r.get('id', '?'):<14} {r['score']}/5  {where}{span}{road}  "
            f"[{f.get('degPerMi', 0):.0f} deg/mi, run {f.get('longestRunMi', 0):.1f} mi, wooded {wd}, hills {hl} ft/mi]"
            f"  {r['why']}" + (f"  #{' #'.join(r['tags'])}" if r["tags"] else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_add = sub.add_parser("add", help="add a rating")
    where = a_add.add_mutually_exclusive_group(required=True)
    where.add_argument("--route", help="route id from loops.json")
    where.add_argument("--discovery", help="a discovery/*.geojson file")
    a_add.add_argument("--rev", action="store_true", help="the stretch's reverse direction")
    a_add.add_argument("--miles", help="mile range along the route, e.g. 8-10")
    a_add.add_argument("--road", help="road name from the route's turn list, e.g. 'FM 455'")
    a_add.add_argument("--nth", type=int, help="which time the route is on --road, if more than once")
    a_add.add_argument("--rank", type=int, help="discovered section's rank")
    a_add.add_argument("--way", type=int, help="an OSM way id in the discovered section")
    a_add.add_argument("--score", type=int, required=True, choices=range(1, 6))
    a_add.add_argument("--why", default="")
    a_add.add_argument("--tags", default="", help="comma-separated, e.g. wooded,sweepers")
    a_add.add_argument("--date", default=dt.date.today().isoformat())
    a_add.add_argument("--offline", action="store_true", help="no WorldCover / terrain fetches")
    a_add.add_argument("--dry-run", action="store_true", help="print the entry, don't save")
    a_imp = sub.add_parser("import", help="add ratings exported from the app (Rate the roads -> Share)")
    a_imp.add_argument("file", help="drive-mode-ratings-<date>.json")
    a_imp.add_argument("--offline", action="store_true", help="no WorldCover / terrain fetches")
    a_imp.add_argument("--dry-run", action="store_true", help="show what would change, don't save")
    sub.add_parser("check", help="validate data/ratings.json")
    sub.add_parser("list", help="one line per rating")
    a = ap.parse_args(argv)

    doc = load()
    if a.cmd == "check":
        errs, warns = validate(doc)
        for w in warns:
            print("warning:", w)
        for e in errs:
            print("error:", e)
        print(f"{len(doc['ratings'])} ratings, {len(errs)} errors, {len(warns)} warnings")
        return 1 if errs else 0
    if a.cmd == "list":
        for r in doc["ratings"]:
            print(summary(r))
        return 0
    if a.cmd == "import":
        try:
            export = json.loads(Path(a.file).read_text(encoding="utf-8-sig"))
            added, updated, problems = import_export(doc, export, sources=None if a.offline else online_sources,
                                                     discovered=discovery_features())
        except (ValueError, OSError) as e:
            print("error:", e)
            return 2
        for p in problems:
            print("skipped", p)
        for r in added:
            print("added  ", summary(r))
        for r in updated:
            print("updated", summary(r))
        errs, warns = validate(doc)
        for w in warns:
            print("warning:", w)
        if errs:
            print("error: the file wouldn't validate:", *errs, sep="\n  ")
            return 2
        print(f"{len(added)} added, {len(updated)} updated, {len(problems)} skipped")
        if (added or updated) and not a.dry_run:
            save(doc)
            print(f"saved to {RATINGS_FILE.relative_to(ROOT)}")
        return 1 if problems else 0

    tags = [t.strip() for t in a.tags.split(",") if t.strip()]
    common = dict(score=a.score, why=a.why, tags=tags, date=a.date)
    try:
        if a.route:
            entry = route_entry(a.route, rev=a.rev, miles=a.miles, road=a.road, nth=a.nth,
                                sources=None if a.offline else online_sources,
                                discovered=discovery_features(), **common)
        else:
            entry = discovery_entry(a.discovery, rank=a.rank, way=a.way, **common)
    except (ValueError, FileNotFoundError) as e:
        print("error:", e)
        return 2
    entry = add(doc, entry)
    errs, _ = validate(doc)
    if errs:
        print("error: the new entry doesn't validate:", *errs, sep="\n  ")
        return 2
    print(summary(entry))
    if a.dry_run:
        print(json.dumps(dict(entry, coords=f"<{len(entry['coords'])} points>"), indent=1, ensure_ascii=False))
    else:
        save(doc)
        print(f"saved to {RATINGS_FILE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
