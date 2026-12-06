"""Drive audit (scripts/audit_loops.py) on synthetic routes and a tiny OSM network.
Run: python -m unittest discover tests"""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import audit_loops as A  # noqa: E402
from build_loops import line_length  # noqa: E402

START = (-97.12, 33.50)
DLNG = 1 / (111320 * math.cos(math.radians(START[1])))
DLAT = 1 / 110574
MI = 1609.344


def xy(x, y):
    return [START[0] + x * DLNG, START[1] + y * DLAT]


def straight(x0, x1, y=0, step=50):
    return [xy(x, y) for x in range(x0, x1 + 1, step)]


def wiggly(x0, x1, y=0, amp=60, wavelength=400, step=10):
    return [xy(x, y + amp * math.sin(2 * math.pi * x / wavelength)) for x in range(x0, x1 + 1, step)]


def ins(d, street, roads=None):
    out = {"d": d, "msg": f"Turn onto {street}", "street": street}
    if roads:
        out["roads"] = roads
    return out


# ---------------------------------------------------------------- a tiny OSM network
class Net:
    """Builds Overpass-like ways with shared node ids at shared points."""

    def __init__(self):
        self.ids, self.ways, self.next_node, self.next_way = {}, [], 1, 1

    def node(self, p):
        k = (round(p[0], 7), round(p[1], 7))
        if k not in self.ids:
            self.ids[k] = self.next_node
            self.next_node += 1
        return self.ids[k]

    def way(self, coords, name, highway="unclassified"):
        w = {"type": "way", "id": self.next_way, "nodes": [self.node(p) for p in coords],
             "geometry": [{"lon": p[0], "lat": p[1]} for p in coords], "tags": {"highway": highway, "name": name}}
        self.next_way += 1
        self.ways.append(w)
        return w


def network():
    """Main Rd: straight east-west, 0-8 km. Twisty Rd: a curvy road 2 km north from x=2-6 km, joined
    to Main Rd by Link A (x=2 km) and Link B (x=6 km), with a farm lane off each corner so Twisty Rd
    is a section of its own. One residential street joins Main Rd at x=1 km."""
    n = Net()
    n.way(straight(0, 8000), "Main Rd")
    n.way([xy(2000, y) for y in range(0, 2001, 50)], "Link A")
    n.way([xy(6000, y) for y in range(0, 2001, 50)], "Link B")
    n.way(wiggly(2000, 6000, y=2000, amp=60), "Twisty Rd")
    n.way([xy(2000, y) for y in range(2000, 2501, 50)], "Farm Ln W")
    n.way([xy(6000, y) for y in range(2000, 2501, 50)], "Farm Ln E")
    side = n.node(xy(1000, 0))
    return n, side


def fake_tiles(net, side):
    def tile(kind, t, q, compact=None):
        if kind == "roads":
            return {"elements": net.ways}
        if kind == "sidestreets":
            return {"elements": [{"type": "node", "id": side}]}
        return {"elements": []}
    return tile


def area():
    net, side = network()
    box = (START[0] - 0.01, START[1] - 0.01, START[0] + 0.1, START[1] + 0.05)
    return A.Area(box, tile=fake_tiles(net, side), log=lambda *a, **k: None)


MAIN_ROUTE = {"coords": straight(0, 8000), "lengthM": line_length(straight(0, 8000)),
              "instructions": [ins(0, "Main Rd")]}
LOOP = {"id": "loop-test", "name": "Test loop", "via": [xy(4000, 0)], "loopMin": 30}


class Sections(unittest.TestCase):
    def test_route_number_wins_over_street_name(self):
        self.assertEqual(A.road_of({"street": "Main St", "roads": ["FM-455"]}), "FM 455")
        self.assertEqual(A.road_of({"street": "W White St", "roads": ["US-377 N"]}), "US 377")
        self.assertEqual(A.road_of({"street": "Oak Ln"}), "Oak Ln")

    def test_adjacent_turns_on_one_road_merge_and_count_turns(self):
        route = {"lengthM": 9000, "coords": straight(0, 9000), "instructions": [
            ins(0, "Farm Rd"), ins(3000, "W FM 455", ["FM-455"]), ins(4500, "Main St", ["FM-455"]), ins(6000, "Oak Ln")]}
        spans = A.road_spans(route)
        self.assertEqual([(s["road"], s["fromM"], s["toM"], s["turns"]) for s in spans],
                         [("Farm Rd", 0, 3000, 1), ("FM 455", 3000, 6000, 2), ("Oak Ln", 6000, 9000, 1)])

    def test_short_streets_in_a_row_are_one_section(self):
        # 3 km Farm Rd, then four 400 m streets (a subdivision), then 3 km Oak Ln
        instr = [ins(0, "Farm Rd")] + [ins(3000 + 400 * k, n) for k, n in enumerate(("Summit", "Knoll", "Glen", "Wood"))] \
            + [ins(4600, "Oak Ln")]
        route = {"lengthM": 7600, "coords": straight(0, 7600), "instructions": instr}
        secs = A.route_sections(route)
        self.assertEqual([s["road"] for s in secs], ["Farm Rd", "Summit, Knoll, Glen, ...", "Oak Ln"])
        self.assertEqual(secs[1]["names"], ["Summit", "Knoll", "Glen", "Wood"])
        self.assertEqual((secs[1]["fromM"], secs[1]["toM"], secs[1]["turns"]), (3000, 4600, 4))

    def test_long_road_is_cut_into_equal_parts_and_sections_cover_the_route(self):
        route = {"lengthM": 10 * MI, "coords": straight(0, round(10 * MI)), "instructions": [ins(0, "FM 922", ["FM-922"])]}
        secs = A.route_sections(route)
        self.assertEqual(len(secs), 4)
        self.assertEqual([s["part"] for s in secs], ["1/4", "2/4", "3/4", "4/4"])
        self.assertEqual(secs[0]["fromM"], 0)
        self.assertEqual(secs[-1]["toM"], round(10 * MI))
        for a, b in zip(secs, secs[1:]):
            self.assertEqual(a["toM"], b["fromM"])

    def test_a_short_connector_between_long_roads_joins_the_one_before(self):
        route = {"lengthM": 6300, "coords": straight(0, 6300),
                 "instructions": [ins(0, "Farm Rd"), ins(3000, "Short St"), ins(3300, "Oak Ln")]}
        secs = A.route_sections(route)
        self.assertEqual([(s["road"], s["fromM"], s["toM"]) for s in secs],
                         [("Farm Rd", 0, 3300), ("Oak Ln", 3300, 6300)])

    def test_weak_runs_join_neighbours_up_to_a_length(self):
        secs = [{"weak": w, "miles": 2.0} for w in (True, True, False, True, True, True, True)]
        self.assertEqual(A.weak_runs(secs, max_mi=5), [(0, 1), (3, 4), (5, 6)])
        self.assertEqual(A.weak_runs(secs, max_mi=99), [(0, 1), (3, 6)])


class Scoring(unittest.TestCase):
    def base(self, **kw):
        sec = {"miles": 2.0, "degPerMi": 150.0, "longestRunMi": 1.0, "curves": 5, "wooded": 0.5,
               "hillsFtPerMi": 100.0, "sideStreetsPerMi": 0.0, "townJunctions": 0.0, "builtUp": 0.0, "stops": [],
               "streetShare": 0.0, "turnsPerMi": 0.5}
        sec.update(kw)
        return sec

    def test_subdivision_streets_quarter_the_score(self):
        road = A.section_score(self.base())
        maze = A.section_score(self.base(streetShare=1.0, turnsPerMi=4.0))
        county = A.section_score(self.base(streetShare=1.0, turnsPerMi=0.5))  # a county road tagged residential
        self.assertAlmostEqual(maze, road / 4, places=2)
        self.assertEqual(county, road)
        self.assertIn("subdivision / back streets (4.0 turns/mi)", A.flags(self.base(streetShare=1.0, turnsPerMi=4.0)))

    def test_flags_name_the_reasons(self):
        f = A.flags(self.base(degPerMi=5.0, longestRunMi=0.0, curves=1, wooded=0.05, hillsFtPerMi=30.0, builtUp=0.3))
        self.assertTrue(f[0].startswith("straight"))
        self.assertTrue(any(x.startswith("town / built-up (30% built") for x in f))
        self.assertTrue(any(x.startswith("open and flat") for x in f))
        self.assertEqual(A.flags(self.base()), [])

    def test_via_note(self):
        vias = [1000, 5000, 9000]
        self.assertEqual(A.via_note(4000, 6000, vias), "replace via 2")
        self.assertEqual(A.via_note(2000, 3000, vias), "insert between via 1 and via 2")
        self.assertEqual(A.via_note(0, 500, vias), "insert before via 1")
        self.assertEqual(A.via_note(9500, 9900, vias), "insert after via 3")

    def test_verdicts(self):
        good = {"score": 0.9, "weakShare": 0.2, "goodShare": 0.6}
        bad = {"score": 0.05, "weakShare": 0.9, "goodShare": 0.0}
        self.assertEqual(A.verdict(good, 0.9)[0], "fine")
        self.assertEqual(A.verdict(bad, 0.1)[0], "consider dropping")
        self.assertEqual(A.verdict(bad, 0.4)[0], "improve")
        self.assertEqual(A.verdict(dict(bad, score=0.3, goodShare=0.2), 0.31)[0], "keep (no easy fix)")
        self.assertEqual(A.verdict(dict(bad, score=0.3), 0.6, {"name": "X", "share": 0.8})[0], "consider dropping")


class OnTheMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.area = area()

    def test_osm_signals_along_the_route(self):
        secs = A.score_route(MAIN_ROUTE, self.area)
        self.assertEqual(len(secs), 2)  # 8 km = ~5 mi, two parts
        self.assertTrue(all(s["weak"] for s in secs))
        self.assertTrue(secs[0]["reasons"][0].startswith("straight"))
        self.assertEqual(secs[0]["streetShare"], 0.0)
        self.assertGreater(secs[0]["sideStreetsPerMi"], 0)   # the residential junction at 1 km
        self.assertEqual(secs[1]["sideStreetsPerMi"], 0)

    def test_off_the_mapped_roads_counts_as_streets(self):
        off = straight(2500, 5500, y=1000)  # between the two links
        self.assertEqual(A.street_share(off, self.area.road_pts()), 1.0)

    def test_dead_end_detection(self):
        by_name = {s["names"][0]: s for s in self.area.secs}
        self.assertTrue(self.area.dead_end(by_name["Farm Ln W"]))
        self.assertFalse(self.area.dead_end(by_name["Twisty Rd"]))

    def test_swap_for_the_straight_road(self):
        res = A.audit_route(LOOP, MAIN_ROUTE, self.area)
        self.assertEqual(len(res["swaps"]), 1)
        sw = res["swaps"][0]
        self.assertEqual(sw["names"], ["Twisty Rd"])
        self.assertEqual(len(sw["viaPoints"]), 2)
        self.assertFalse(sw["deadEnd"])
        self.assertEqual(res["fixes"][sw["fix"]]["where"], "replace via 1")
        # Main Rd 0-8 km becomes 2 km + Link A + Twisty Rd + Link B + 2 km: a few minutes more
        self.assertGreater(sw["addMin"], 0)
        self.assertLess(sw["addMin"], 15)
        self.assertGreater(res["after"], res["summary"]["score"])

    def test_no_swaps_for_a_stretch(self):
        res = A.audit_route(dict(LOOP, kind="stretch"), MAIN_ROUTE, self.area)
        self.assertEqual(res["swaps"], [])
        self.assertEqual(res["mode"], "stretches")

    def test_a_candidate_already_driven_is_marked(self):
        other = A.PointGrid(p for p, _, _ in A.resample(wiggly(2000, 6000, y=2000), 25.0))
        res = A.audit_route(LOOP, MAIN_ROUTE, self.area, others={"Other drive": other})
        self.assertEqual(res["swaps"][0]["onDrives"], ["Other drive"])

    def test_overlap_with_a_better_drive_suggests_dropping(self):
        routes = {"a": straight(0, 8000), "b": straight(0, 8000)[:120], "c": wiggly(0, 4000, y=5000)}
        ov = A.overlaps(routes)
        self.assertEqual(ov["b"][0], "a")
        self.assertGreater(ov["b"][1], 0.95)
        self.assertLess(ov["c"][1], 0.1)
        mk = lambda i, s: {"id": i, "summary": {"score": s, "weakShare": 0.9, "goodShare": 0.0, "miles": 3}, "after": s}
        audits = A.finish([mk("a", 0.5), mk("b", 0.3), mk("c", 0.05)], routes, {"a": "A", "b": "B", "c": "C"})
        v = {x["id"]: x["verdict"] for x in audits}
        self.assertEqual(v["b"], "consider dropping")
        self.assertEqual(audits[0]["id"], "c")  # most in need first


if __name__ == "__main__":
    unittest.main()
