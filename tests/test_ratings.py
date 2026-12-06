"""Section ratings (scripts/ratings.py) on synthetic routes. Run: python -m unittest discover tests"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import ratings as R  # noqa: E402
from build_loops import line_length  # noqa: E402

START = (-97.12, 33.50)
DLNG = 1 / (111320 * math.cos(math.radians(START[1])))
DLAT = 1 / 110574


def xy(x, y):
    return [START[0] + x * DLNG, START[1] + y * DLAT]


def wiggly(x0, x1, amp=60, wavelength=400, step=10):
    return [xy(x, amp * math.sin(2 * math.pi * x / wavelength)) for x in range(x0, x1 + 1, step)]


def straight(x0, x1, y=0, step=50):
    return [xy(x, y) for x in range(x0, x1 + 1, step)]


# 0-3 km straight on Farm Rd, 3-6 km wiggly on FM 455 (two turns), 6-8 km straight on Oak Ln
COORDS = straight(0, 3000) + wiggly(3000, 6000)[1:] + straight(6000, 8000)[1:]
LENGTH = round(line_length(COORDS))
INSTR = [
    {"d": 0, "msg": "Head east on Farm Rd", "street": "Farm Rd"},
    {"d": 3000, "msg": "Turn left onto W FM 455/FM-455", "street": "W FM 455", "roads": ["FM-455"]},
    {"d": 4500, "msg": "Follow Main St/FM-455", "street": "Main St", "roads": ["FM-455"]},
    {"d": 6000 + (LENGTH - 8000), "msg": "Turn right onto Oak Ln", "street": "Oak Ln"},
]
LOOPS = {
    "loop-test": {"id": "loop-test", "buildKey": "aaa111"},
    "stretch-test": {"id": "stretch-test", "kind": "stretch", "buildKey": "bbb222"},
}


class RouteFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        doc = {"id": "x", "lengthM": LENGTH, "coords": COORDS, "instructions": INSTR}
        for name in ("loop-test", "stretch-test", "stretch-test-rev"):
            (self.dir / f"{name}.json").write_text(json.dumps(dict(doc, id=name)), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def entry(self, route="loop-test", **kw):
        kw = {"score": 4, "why": "nice", "tags": ["sweepers"], "date": "2026-12-14", **kw}
        return R.route_entry(route, loops=LOOPS, routes_dir=self.dir, **kw)


class TestParsing(unittest.TestCase):
    def test_miles(self):
        self.assertEqual(R.parse_miles("8-10"), (round(8 * R.MI), round(10 * R.MI)))
        self.assertEqual(R.parse_miles("1.5 - 2"), (round(1.5 * R.MI), round(2 * R.MI)))
        for bad in ("10-8", "8", "a-b"):
            with self.assertRaises(ValueError):
                R.parse_miles(bad)

    def test_road_names(self):
        self.assertEqual(R.norm_road("W FM 455"), "FM 455")
        self.assertEqual(R.norm_road("FM-455"), "FM 455")
        self.assertEqual(R.norm_road("fm 455 e"), "FM 455")
        self.assertEqual(R.norm_road("Highway 377 N"), "HIGHWAY 377")
        self.assertEqual(R.norm_road("N St"), "N ST")  # a two-word name keeps its letter


class TestRouteRatings(RouteFixture):
    def test_spans_merge_adjacent_turns(self):
        doc = {"lengthM": LENGTH, "instructions": INSTR}
        spans = R.road_spans(doc, "FM 455")
        self.assertEqual([(a, z) for a, z, _ in spans], [(3000, INSTR[3]["d"])])
        self.assertEqual(R.road_spans(doc, "Main St")[0][:2], (4500, INSTR[3]["d"]))
        self.assertEqual(R.road_spans(doc, "Oak Ln")[0][1], LENGTH)
        self.assertEqual(R.road_spans(doc, "Elm St"), [])

    def test_section_coords_have_exact_ends(self):
        c = R.section_coords(COORDS, 1000, 2000)
        self.assertAlmostEqual(line_length(c), 1000, delta=3)
        self.assertAlmostEqual(c[0][0], xy(1000, 0)[0], delta=2e-5)

    def test_by_miles(self):
        e = self.entry(miles="1-2")
        self.assertEqual((e["fromM"], e["toM"]), (round(R.MI), round(2 * R.MI)))
        self.assertEqual(e["source"], "route")
        self.assertEqual(e["buildKey"], "aaa111")
        self.assertNotIn("direction", e)
        self.assertEqual(e["featuresFrom"], ["route"])
        self.assertIsNone(e["features"]["wooded"])

    def test_by_road_measures_the_curves(self):
        e = self.entry(road="FM 455")
        self.assertEqual(e["road"], "FM 455")
        f = e["features"]
        self.assertGreater(f["degPerMi"], 80)
        self.assertEqual(f["curves"], 5)
        self.assertGreater(f["longestRunMi"], 1.5)
        flat = self.entry(road="Farm Rd")["features"]
        self.assertEqual((flat["degPerMi"], flat["curves"]), (0.0, 1))

    def test_stretch_needs_direction(self):
        self.assertEqual(self.entry("stretch-test", road="Oak Ln")["direction"], "fwd")
        self.assertEqual(self.entry("stretch-test", road="Oak Ln", rev=True)["direction"], "rev")
        with self.assertRaises(ValueError):
            self.entry(road="Oak Ln", rev=True)  # a loop has no reverse

    def test_bad_requests(self):
        with self.assertRaises(ValueError):
            self.entry()  # neither miles nor road
        with self.assertRaises(ValueError):
            self.entry(miles="1-2", road="Oak Ln")
        with self.assertRaises(ValueError):
            self.entry(miles="1-50")  # past the end
        with self.assertRaises(ValueError):
            self.entry("loop-nope", miles="1-2")
        with self.assertRaises(ValueError):
            self.entry(road="Elm St")

    def test_road_more_than_once_needs_nth(self):
        instr = INSTR + [{"d": LENGTH - 500, "msg": "Turn onto Farm Rd", "street": "Farm Rd"}]
        doc = {"id": "loop-test", "lengthM": LENGTH, "coords": COORDS, "instructions": instr}
        (self.dir / "loop-test.json").write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "2 times"):
            self.entry(road="Farm Rd")
        self.assertEqual(self.entry(road="Farm Rd", nth=2)["fromM"], LENGTH - 500)

    def test_online_sources_are_used(self):
        class Trees:
            def share(self, lng, lat):
                return 1.0

            def built_share(self, lng, lat, radius=None):
                return 0.02

        e = self.entry(road="FM 455", sources=lambda c: (Trees(), None))
        self.assertEqual(e["features"]["wooded"], 1.0)
        self.assertEqual(e["featuresFrom"], ["route", "worldcover"])


def feature(coords, rank, **props):
    return {"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords},
            "properties": {"rank": rank, "name": f"Road {rank}", **props}}


class TestDiscovery(RouteFixture):
    def setUp(self):
        super().setUp()
        self.feats = [
            feature(wiggly(3000, 6000), 1, osmWays=[11, 12], miles=1.9, degPerMi=120, curves=5, curvyMi=1.8,
                    longestRunMi=1.8, wooded=0.7, builtUp=0.02, hillsFtPerMi=150, reliefFt=90,
                    sideStreetsPerMi=1.0, townJunctions=3.0),
            feature(straight(3000, 6000, y=300), 2, osmWays=[21], wooded=0.0, sideStreetsPerMi=9.0),  # parallel, 300 m off
        ]
        self.path = self.dir / "disc.geojson"
        self.path.write_text(json.dumps({"type": "FeatureCollection", "features": self.feats}), encoding="utf-8")

    def test_match_only_roads_alongside(self):
        rated = R.section_coords(COORDS, 2900, INSTR[3]["d"] + 100)
        hits = R.match_discovery(rated, self.feats)
        self.assertEqual([f["properties"]["rank"] for f, _ in hits], [1])

    def test_route_rating_borrows_discovery_features(self):
        e = self.entry(road="FM 455", discovered=self.feats)
        self.assertEqual(e["osmWays"], [11, 12])
        self.assertEqual(e["features"]["sideStreetsPerMi"], 1.0)
        self.assertEqual(e["features"]["wooded"], 0.7)  # offline: wooded from the discovered section
        self.assertEqual(e["featuresFrom"], ["route", "discovery"])
        self.assertGreater(e["features"]["degPerMi"], 80)  # geometry is always measured on the route itself

    def test_discovery_rating(self):
        e = R.discovery_entry(self.path, rank=1, score=5, why="great", tags=["wooded"], date="2026-12-14")
        self.assertEqual((e["source"], e["osmWays"], e["road"]), ("discovery", [11, 12], "Road 1"))
        self.assertEqual(e["features"]["hillsFtPerMi"], 150)
        self.assertEqual(R.discovery_entry(self.path, way=21, score=1, why="", date="2026-12-14")["road"], "Road 2")
        with self.assertRaises(ValueError):
            R.discovery_entry(self.path, rank=9, score=1, why="", date="2026-12-14")


class TestFile(RouteFixture):
    def doc(self):
        d = R.empty_doc()
        R.add(d, self.entry(road="FM 455"))
        R.add(d, self.entry("stretch-test", miles="0.5-1", rev=True, score=2, why="town", tags=["town"]))
        return d

    def check(self, d):
        return R.validate(d, loops=LOOPS, routes_dir=self.dir)

    def test_ids_and_round_trip(self):
        d = self.doc()
        self.assertEqual([r["id"] for r in d["ratings"]], ["2026-12-14#1", "2026-12-14#2"])
        text = R.dumps(d)
        self.assertEqual(json.loads(text), d)
        line = next(ln for ln in text.splitlines() if '"coords"' in ln)
        self.assertTrue(line.rstrip().endswith("]],"))  # one line per coordinate list
        self.assertEqual(self.check(d), ([], []))

    def test_errors(self):
        cases = [
            ("score", 6, "score"), ("score", True, "score"), ("date", "14/12/2026", "date"),
            ("tags", ["Bad Tag"], "tags"), ("coords", [[0, 0]], "coords"), ("colour", "red", "unknown"),
            ("direction", None, "direction"), ("fromM", 9000, "fromM"),
        ]
        for key, val, msg in cases:
            d = self.doc()
            r = d["ratings"][1]
            if val is None:
                del r[key]
            else:
                r[key] = val
            errs, _ = self.check(d)
            self.assertTrue(any(msg in e for e in errs), (key, errs))
        d = self.doc()
        d["ratings"][1]["id"] = d["ratings"][0]["id"]
        self.assertTrue(self.check(d)[0])

    def test_discovery_entry_rules(self):
        d = R.empty_doc()
        R.add(d, {"date": "2026-12-14", "source": "discovery", "coords": straight(0, 500), "osmWays": [5],
                  "score": 3, "why": "", "tags": [], "features": {}})
        self.assertEqual(self.check(d)[0], [])
        d["ratings"][0]["fromM"] = 0
        self.assertTrue(self.check(d)[0])

    def test_rebuilt_route_warns(self):
        d = self.doc()
        d["ratings"][0]["buildKey"] = "old"
        errs, warns = self.check(d)
        self.assertEqual(errs, [])
        self.assertTrue(any("rebuilt" in w for w in warns))

    def test_repo_file_is_valid(self):
        doc = R.load()
        errs, _ = R.validate(doc)
        self.assertEqual(errs, [])
        self.assertEqual(R.RATINGS_FILE.read_text(encoding="utf-8"), R.dumps(doc))


if __name__ == "__main__":
    unittest.main()
