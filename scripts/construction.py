#!/usr/bin/env python3
"""Construction along the drives, from TomTom's live traffic incidents (road works and lane closures).

Run by the deploy Action on every push and once a day (~1 TomTom request per route file). It writes
one small file for the app and nothing else: the routes don't change, and the file isn't committed.

  TOMTOM_KEY=... python scripts/construction.py _site/data/construction.json

Output: {"checkedAt": ISO time, "routes": {"<route file>": [{"fromM", "toM", "road"}]}}. A route that
couldn't be checked is left out; one with no construction has an empty list. Standard library only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_loops import KeyRejected, haversine, http_fetch, resample  # noqa: E402

ROUTES_DIR = Path(__file__).resolve().parent.parent / "data" / "routes"
INCIDENTS = "https://api.tomtom.com/traffic/services/5/incidentDetails"
FIELDS = "{incidents{geometry{type,coordinates},properties{iconCategory,roadNumbers}}}"
CATEGORIES = (7, 9)   # lane closed, road works
BOX_PAD = 0.003       # degrees around the route (~300 m)
MAX_BOX_KM2 = 9000.0  # TomTom takes at most 10,000 km² per request
STEP_M = 50.0
NEAR_M = 30.0         # same road when this close...
ALONG_DEG = 35.0      # ...and running the same way (either direction), so crossing roads don't count
JOIN_M = 800.0        # works on one road closer together than this are one entry
MIN_M = 100.0


def boxes(coords):
    """Boxes (w, s, e, n) covering the line, split along it until each is small enough."""
    w, e = min(p[0] for p in coords) - BOX_PAD, max(p[0] for p in coords) + BOX_PAD
    s, n = min(p[1] for p in coords) - BOX_PAD, max(p[1] for p in coords) + BOX_PAD
    if haversine((w, s), (e, s)) * haversine((w, s), (w, n)) / 1e6 <= MAX_BOX_KM2 or len(coords) < 3:
        return [(w, s, e, n)]
    half = len(coords) // 2
    return boxes(coords[:half + 1]) + boxes(coords[half:])


def incidents(coords, key, fetch=http_fetch):
    """[(line, road number or None)] of the works reported around the route now."""
    out = []
    for box in boxes(coords):
        q = {"key": key, "bbox": ",".join(f"{v:.5f}" for v in box), "fields": FIELDS, "language": "en-US",
             "categoryFilter": ",".join(map(str, CATEGORIES)), "timeValidityFilter": "present"}
        for i in fetch(INCIDENTS + "?" + urllib.parse.urlencode(q)).get("incidents", []):
            g, p = i.get("geometry") or {}, i.get("properties") or {}
            if p.get("iconCategory") in CATEGORIES and g.get("type") == "LineString" and len(g["coordinates"]) > 1:
                out.append((g["coordinates"], (p.get("roadNumbers") or [None])[0]))
    return out


def street_at(instructions, m):
    name = None
    for i in instructions:
        if i["d"] > m:
            break
        name = i.get("street") or name
    return name


def works_along(route_doc, found):
    """Where the route runs through the reported works: [{"fromM", "toM", "road"}] in driving order.
    Works on the other side of the road count too: on a two-lane road both sides are in it."""
    pts = resample(route_doc["coords"], STEP_M)
    spans = []
    for line, number in found:
        works = resample(line, STEP_M / 2)
        if not works:
            continue
        pad = 0.0005
        w, e = min(p[0] for p, _, _ in works) - pad, max(p[0] for p, _, _ in works) + pad
        s, n = min(p[1] for p, _, _ in works) - pad, max(p[1] for p, _, _ in works) + pad
        hits = []
        for p, at, hdg in pts:
            if w <= p[0] <= e and s <= p[1] <= n and any(
                    abs((hdg - h + 90) % 180 - 90) <= ALONG_DEG and haversine(p, q) <= NEAR_M for q, _, h in works):
                hits.append(at)
        run = None
        for at in hits + [None]:
            if run and at is not None and at - run[1] <= 2.5 * STEP_M:
                run[1] = at
                continue
            if run and run[1] - run[0] >= MIN_M:
                road = number.replace("-", " ") if number else street_at(route_doc.get("instructions", []), sum(run) / 2)
                spans.append([run[0], run[1], road and re.sub(r"\s+", " ", road)])
            run = None if at is None else [at, at]
    out = []
    for a, z, road in sorted(spans, key=lambda x: (x[0], x[1])):
        same = next((o for o in reversed(out) if o["road"] == road and a - o["toM"] <= JOIN_M), None)
        if same:
            same["toM"] = max(same["toM"], round(z))
        else:
            out.append({"fromM": round(a), "toM": round(z), "road": road})
    return out


def check_all(key, routes_dir=ROUTES_DIR, fetch=http_fetch, log=print):
    routes = {}
    for f in sorted(Path(routes_dir).glob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        try:
            routes[f.stem] = works_along(doc, incidents(doc["coords"], key, fetch))
        except KeyRejected as e:
            log(f"  stopped: {e}")
            break
        except Exception as e:  # one route's hiccup shouldn't cost the others
            log(f"  {f.stem}: not checked ({str(e)[:120]})")
            continue
        if routes[f.stem]:
            log(f"  {f.stem}: " + ", ".join(f"{s['road']} mi {s['fromM'] / 1609.344:.1f}-{s['toM'] / 1609.344:.1f}"
                                            for s in routes[f.stem]))
    return routes


def main(argv):
    key = os.environ.get("TOMTOM_KEY", "").strip()
    if not key or len(argv) != 1:
        print("needs TOMTOM_KEY and one output path")
        return 1
    routes = check_all(key)
    print(f"Construction: checked {len(routes)} route(s), {sum(bool(r) for r in routes.values())} with works.")
    if not routes:
        return 1  # nothing learned: leave the file out, and the app says nothing
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    Path(argv[0]).write_text(json.dumps({"checkedAt": now, "routes": routes}, separators=(",", ":")) + "\n",
                             encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
