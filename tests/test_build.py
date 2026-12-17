"""Run with: python3 -m unittest discover tests"""
import json
import math
import os
import shutil
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_loops as B  # noqa: E402

os.environ.pop("DRIVE_MODE_HOME", None)  # set on the owner's PC: tests never use the real one
START = (-97.12, 34.50)
DLNG = 1 / (111320 * math.cos(math.radians(34.5)))
DLAT = 1 / 110574


def path(moves, start=START):
    pts = [list(start)]
    for dx, dy, steps in moves:
        x0, y0 = pts[-1]
        for k in range(1, steps + 1):
            pts.append([x0 + dx * DLNG * k / steps, y0 + dy * DLAT * k / steps])
    return pts


def xy(x, y):
    """Metres east/north of START -> [lng, lat]."""
    return [START[0] + x * DLNG, START[1] + y * DLAT]


def synthetic_points():
    """East 5 km, 1 km spur south and back, north 3 km, west 5 km, south 3 km."""
    return path([(5000, 0, 50), (0, -1000, 10), (0, 1000, 10), (0, 3000, 30), (-5000, 0, 50), (0, -3000, 30)])


def tt_route(coords, instructions=None, sections=None):
    """A TomTom-shaped route for these coordinates."""
    length = B.line_length(coords)
    return {"routes": [{
        "summary": {"lengthInMeters": round(length), "travelTimeInSeconds": round(length / 15)},
        "legs": [{"points": [{"latitude": y, "longitude": x} for x, y in coords]}],
        "guidance": {"instructions": instructions or [
            {"routeOffsetInMeters": 0, "instructionType": "LOCATION_DEPARTURE", "maneuver": "DEPART", "message": "Leave"},
            {"routeOffsetInMeters": 1000, "instructionType": "TURN", "maneuver": "TURN_LEFT", "message": "Turn left onto FM 51", "roadNumbers": ["FM-51"]},
            {"routeOffsetInMeters": round(length), "instructionType": "LOCATION_ARRIVAL", "maneuver": "ARRIVE", "message": "You have arrived"},
        ]},
        "sections": sections or [],
    }]}


def fake_response():
    pts = synthetic_points()
    legs = [pts[:61], pts[60:]]
    return {"routes": [{
        "summary": {"lengthInMeters": 18000, "travelTimeInSeconds": 1500},
        "legs": [{"points": [{"latitude": y, "longitude": x} for x, y in leg]} for leg in legs],
        "guidance": {"instructions": [
            {"routeOffsetInMeters": 0, "instructionType": "LOCATION_DEPARTURE", "maneuver": "DEPART", "message": "Leave from Main St"},
            {"routeOffsetInMeters": 5000, "instructionType": "TURN", "maneuver": "TURN_RIGHT", "message": "Turn right onto FM 7", "roadNumbers": ["FM-7"]},
            {"routeOffsetInMeters": 6000, "instructionType": "LOCATION_WAYPOINT", "maneuver": "WAYPOINT_REACHED", "message": "You have reached your waypoint"},
            {"routeOffsetInMeters": 10000, "instructionType": "TURN", "maneuver": "TURN_LEFT", "message": "Turn left onto OK-110", "roadNumbers": ["OK-110"], "street": "Highway 110"},
            {"routeOffsetInMeters": 18000, "instructionType": "LOCATION_ARRIVAL", "maneuver": "ARRIVE", "message": "You have arrived"},
        ]},
    }]}


def gpx_text(coords, name="Wichita Hills Twisties", kind="trk"):
    if kind == "trk":
        body = "<trk><name>{}</name><trkseg>{}</trkseg></trk>".format(
            name, "".join(f'<trkpt lat="{y:.6f}" lon="{x:.6f}"><ele>300</ele></trkpt>' for x, y in coords))
    else:
        body = "<rte><name>{}</name>{}</rte>".format(name, "".join(f'<rtept lat="{y:.6f}" lon="{x:.6f}"/>' for x, y in coords))
    return f'<?xml version="1.0"?><gpx version="1.1" creator="Kurviger" xmlns="http://www.topografix.com/GPX/1/1">{body}</gpx>'


class TempRepo:
    """Point the build script at a throwaway copy of the repo layout."""
    def __enter__(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "data").mkdir()
        (self.dir / "gpx-inbox").mkdir()
        self.saved = {k: getattr(B, k) for k in ("ROOT", "LOOPS_FILE", "ROUTES_DIR", "GPX_DIR", "INBOX")}
        B.ROOT, B.LOOPS_FILE = self.dir, self.dir / "data" / "loops.json"
        B.ROUTES_DIR, B.GPX_DIR, B.INBOX = self.dir / "data" / "routes", self.dir / "data" / "gpx", self.dir / "gpx-inbox"
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(B, k, v)
        shutil.rmtree(self.dir)


class WaypointLoopTests(unittest.TestCase):
    def test_parse_joins_legs_and_filters_instructions(self):
        coords, instr, length, t, _ = B.parse_route(fake_response()["routes"][0])
        instr = B.finish_instructions(instr, True)
        self.assertEqual(len(coords), len(synthetic_points()))
        self.assertEqual([i["msg"] for i in instr],
                         ["Turn right onto FM 7", "Turn left onto OK-110", "Loop complete. You're back at the start."])
        self.assertEqual(B.roads_driven(instr), ["FM-7", "OK-110"])

    def test_spur_detected_near_its_via_point(self):
        coords = B.parse_route(fake_response()["routes"][0])[0]
        spurs = B.find_spurs(coords, [[START[0] + 5000 * DLNG, START[1] - 1000 * DLAT]])
        self.assertEqual(len(spurs), 1, spurs)
        self.assertAlmostEqual(spurs[0]["lengthM"], 1000, delta=120)
        self.assertEqual(spurs[0]["nearVia"], 1)

    def test_no_spur_on_clean_loop(self):
        self.assertEqual(B.find_spurs(path([(5000, 0, 40), (0, 3000, 40), (-5000, 0, 40), (0, -3000, 40)]), []), [])

    def test_build_one_url_and_fields(self):
        calls = []

        def fetch(url, body=None):
            if "searchAlongRoute" in url:
                return {"results": []}
            calls.append((url, body))
            if "routeType=fastest" in url:
                return {"routes": [{"summary": {"lengthInMeters": 200000, "travelTimeInSeconds": 7020}}]}
            return fake_response()

        loop = {"id": "t", "start": list(START), "via": [[-97.06, 34.49]], "approachMin": 0, "loopMin": 0, "loopMi": 0}
        rd, warn = B.build_one(loop, "KEY", home=[-96.80, 32.78], extra={"windingness": "high"}, fetch=fetch)
        url = calls[0][0]
        for part in ("routeType=thrilling", "avoid=tollRoads", "avoid=motorways", "traffic=false", "sectionType=speedLimit",
                     "instructionsType=text", "windingness=high", "34.500000,-97.120000:34.490000,-97.060000:34.500000,-97.120000"):
            self.assertIn(part, url)
        self.assertNotIn("alreadyUsedRoads", url)
        self.assertIn("avoid=alreadyUsedRoads", calls[1][0])  # second try: don't reuse roads
        approach = next(u for u, _ in calls if "routeType=fastest" in u)
        self.assertNotIn("avoid=motorways", approach)
        self.assertNotIn("tollRoads", approach)  # the way to the start may use toll roads
        self.assertEqual(loop["approachKey"], B.APPROACH_VERSION)
        self.assertEqual((loop["loopMin"], loop["loopMi"], loop["approachMin"]), (25, 11, 117))
        self.assertEqual(len(rd["spurs"]), 1)
        self.assertTrue(any("out and back" in w for w in B.limit_warnings(loop, rd)))

    def _pick(self, fresh_coords):
        loop = {"id": "t", "start": list(START), "via": [[START[0] + 5000 * DLNG, START[1] - 1000 * DLAT]]}

        def fetch(url, body=None):
            return tt_route(fresh_coords) if "alreadyUsedRoads" in url else fake_response()
        return B.build_waypoint_loop(loop, "KEY", {}, fetch, log=lambda *_: None)[0]

    def test_prefers_route_without_repeats(self):
        clean = path([(5000, 0, 40), (0, 3000, 40), (-5000, 0, 40), (0, -3000, 40)])  # ~16 km, no spur
        coords = self._pick(clean)[0]
        self.assertEqual(len(coords), len(clean))

    def test_keeps_repeats_when_avoiding_them_is_a_long_detour(self):
        detour = path([(15000, 0, 60), (0, 5000, 40), (-15000, 0, 60), (0, -5000, 40)])  # ~40 km, way slower
        coords = self._pick(detour)[0]
        self.assertEqual(len(coords), len(synthetic_points()))

    # ---- no U-turn rule
    CLEAN = staticmethod(lambda: path([(5000, 0, 50), (0, 3000, 30), (-5000, 0, 50), (0, -3000, 30)]))

    def _near(self, a, b, m=150):
        return B.haversine(a, b) < m

    def test_uturns_found_from_instructions_and_shape(self):
        coords = synthetic_points()
        found = B.uturns(coords, [])
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(found[0]["mouthM"], 5000, delta=60)
        self.assertAlmostEqual(found[0]["tipM"], 6000, delta=60)
        clean = self.CLEAN()
        self.assertEqual(B.uturns(clean, []), [])
        only_instr = B.uturns(clean, [{"d": 9000, "maneuver": "TRY_MAKE_UTURN", "msg": "Try to make a U-turn"}])
        self.assertEqual([u["tipM"] for u in only_instr], [9000])

    def _rule(self, pts, first, answer):
        asked = []

        def ask(points):
            asked.append(points)
            return answer(points)["routes"][0]
        with mock.patch.object(B, "LOOP_MIN", 0):
            out = B.avoid_uturns(pts, B.parse_route(first["routes"][0]), ask, log=lambda *_: None)
        return out, asked

    def test_dead_end_via_moved_back_to_the_junction(self):
        via = [START[0] + 5000 * DLNG, START[1] - 1000 * DLAT]  # 1 km down a dead end
        junction = [START[0] + 5000 * DLNG, START[1]]
        pts = [list(START), via, list(START)]
        out, asked = self._rule(pts, fake_response(),
                                lambda p: tt_route(self.CLEAN()) if self._near(p[1], junction) else fake_response())
        self.assertEqual(len(asked), 1)
        self.assertTrue(self._near(asked[0][1], junction), asked[0])
        self.assertEqual(B.uturns(out[0], out[1]), [])

    def test_keeps_original_when_moving_does_not_help(self):
        via = [START[0] + 5000 * DLNG, START[1] - 1000 * DLAT]
        out, asked = self._rule([list(START), via, list(START)], fake_response(), lambda p: fake_response())
        self.assertEqual(len(out[0]), len(synthetic_points()))

    def _long_spur(self):
        """Square loop with a 4 km out-and-back to via 2 halfway up the east side."""
        return path([(5000, 0, 50), (0, 1500, 15), (4000, 0, 40), (-4000, 0, 40), (0, 1500, 15), (-5000, 0, 50), (0, -3000, 30)])

    def _spur_loop(self, spur):
        """Square loop with an out-and-back (given as (dx, dy) steps out; driven back in reverse) to via 2."""
        back = [(-dx, -dy, n) for dx, dy, n in reversed(spur)]
        return path([(5000, 0, 50), (0, 1500, 15), *spur, *back, (0, 1500, 15), (-5000, 0, 50), (0, -3000, 30)])

    def _stops_for(self, coords, tip_at):
        v1 = [START[0] + 5000 * DLNG, START[1]]
        v3 = [START[0], START[1] + 3000 * DLAT]
        return [list(START), v1, B.point_along(coords, tip_at), v3, list(START)]

    def test_straight_out_and_back_cut_back_to_the_junction(self):
        long_ = self._spur_loop([(4000, 0, 40)])  # 4 km dead straight
        pts = self._stops_for(long_, 6500 + 4000)
        junction = [START[0] + 5000 * DLNG, START[1] + 1500 * DLAT]
        out, asked = self._rule(pts, tt_route(long_), lambda p: tt_route(self.CLEAN()))
        self.assertEqual(len(asked[0]), 5)  # no stop dropped...
        self.assertTrue(self._near(asked[0][2], junction), asked[0][2])  # ...it's moved to the junction
        self.assertEqual(B.uturns(out[0], out[1]), [])

    def test_curvy_out_and_back_kept(self):
        y = lambda i: 40 * math.sin(i * 10 / 300 * 2 * math.pi)
        wiggle = [(10, y(i + 1) - y(i), 1) for i in range(400)]  # ~4 km winding road (300 m bends)
        curvy = self._spur_loop(wiggle)
        tip_at = 6500 + B.line_length(path(wiggle))
        out, asked = self._rule(self._stops_for(curvy, tip_at), tt_route(curvy), lambda p: tt_route(self.CLEAN()))
        self.assertEqual(asked, [])
        self.assertEqual(len(out[0]), len(curvy))

    def test_straight_out_and_back_kept_when_it_leads_somewhere(self):
        long_ = self._spur_loop([(4000, 0, 40)])
        pts = self._stops_for(long_, 6500 + 4000)
        seen = []
        moves, kept = B._uturn_moves(pts, (long_, [], B.line_length(long_), 0, []),
                                     scenic=lambda p: seen.append(p) or "Lake Murray")
        self.assertEqual(kept, {2: "leads to Lake Murray"})
        self.assertNotIn(2, moves)
        self.assertTrue(self._near(seen[0], pts[2], 200))  # asked about the end of the road
        moves, kept = B._uturn_moves(pts, (long_, [], B.line_length(long_), 0, []), scenic=lambda p: "")
        self.assertIn(2, moves)
        moves, kept = B._uturn_moves(pts, (long_, [], B.line_length(long_), 0, []), scenic=lambda p: None)  # lookup failed
        self.assertIn(2, moves)

    def test_keep_and_cut_choices_win(self):
        long_ = self._spur_loop([(4000, 0, 40)])  # straight
        pts = self._stops_for(long_, 6500 + 4000)
        parsed = (long_, [], B.line_length(long_), 0, [])
        asked = []
        moves, kept = B._uturn_moves(pts, parsed, keep={2}, scenic=lambda p: asked.append(p) or "")
        self.assertEqual((moves.get(2), kept), (None, {2: "you asked to keep it"}))
        self.assertEqual(asked, [])  # no lookup needed
        y = lambda i: 40 * math.sin(i * 10 / 300 * 2 * math.pi)
        curvy = self._spur_loop([(10, y(i + 1) - y(i), 1) for i in range(400)])
        pts = self._stops_for(curvy, 6500 + 4000)
        moves, kept = B._uturn_moves(pts, (curvy, [], B.line_length(curvy), 0, []), cut={2})
        self.assertIn(2, moves)
        self.assertEqual(kept, {})

    def test_out_and_back_choices_ignore_bad_numbers(self):
        logged = []
        keep, cut = B.out_and_back_choices({"via": [[0, 0], [1, 1]], "keepOutAndBack": [1, 2, 5, "x"], "cutOutAndBack": [2]},
                                           log=logged.append)
        self.assertEqual((keep, cut), ({1}, {2}))  # cut wins over keep
        self.assertTrue(any("5" in m for m in logged))

    def test_build_key_changes_with_choices(self):
        loop = {"start": [0, 0], "via": [[1, 1]]}
        self.assertNotEqual(B.build_key(loop), B.build_key({**loop, "keepOutAndBack": [1]}))

    def test_scenery_ranks_places_tries_mirrors_and_remembers(self):
        B._scenery_cache.clear()
        calls = []

        def fetch(url, body=None):
            calls.append(url)
            if url.startswith(B.OVERPASS[0]):
                raise ValueError("HTML error page")
            return {"elements": [{"tags": {"leisure": "park", "name": "Flower Park"}},
                                 {"tags": {"tourism": "camp_site"}},
                                 {"tags": {"boundary": "protected_area", "leisure": "park", "name": "Chickasaw National Recreation Area"}}]}
        here = [-96.968, 34.507]
        self.assertEqual(B.scenery(here, fetch, log=lambda *_: None), "Chickasaw National Recreation Area")
        self.assertEqual(len(calls), 2)
        self.assertIn("around%3A500", calls[1])
        self.assertEqual(B.scenery([here[0] + 0.001, here[1]], fetch, log=lambda *_: None), "Chickasaw National Recreation Area")
        self.assertEqual(len(calls), 2)  # remembered: ~90 m away
        self.assertEqual(B._scenic_name([{"tags": {"tourism": "viewpoint"}}]), "a viewpoint")
        self.assertEqual(B._scenic_name([]), "")

    def test_stop_kinds(self):
        self.assertEqual(B.stop_kind({"leisure": "park", "name": "Eisenhower State Park"}), "park")
        self.assertEqual(B.stop_kind({"leisure": "park", "name": "Caney Creek Public Use Area"}), "park")
        self.assertIsNone(B.stop_kind({"leisure": "park", "name": "Jones Park"}))  # a town park
        self.assertEqual(B.stop_kind({"boundary": "protected_area", "name": "Hagerman NWR"}), "park")
        self.assertEqual(B.stop_kind({"natural": "water", "water": "reservoir", "name": "Lake Texoma"}), "lake")
        self.assertEqual(B.stop_kind({"natural": "water", "name": "Lake Lavon"}), "lake")
        self.assertIsNone(B.stop_kind({"natural": "water", "water": "pond", "name": "Lake Bob"}))
        self.assertIsNone(B.stop_kind({"natural": "water", "water": "reservoir", "name": "Oknoname 013003 Reservoir"}))
        self.assertIsNone(B.stop_kind({"natural": "water", "water": "reservoir", "name": "Soil Conservation Service Site 17 Reservoir"}))
        self.assertIsNone(B.stop_kind({"natural": "water", "name": "Soil Convservation Service Site Number 18 Reservoir"}))
        self.assertIsNone(B.stop_kind({"leisure": "park", "name": "Natural Spring Park"}))
        self.assertEqual(B.stop_label("park", {"name": "Ray Roberts Lake State Park - Elm Fork Unit"}), "Ray Roberts Lake State Park")
        self.assertEqual(B.stop_kind({"tourism": "viewpoint"}), "viewpoint")
        self.assertEqual(B.stop_kind({"leisure": "marina", "name": "Highport Marina"}), "marina")
        self.assertIsNone(B.stop_kind({"tourism": "attraction", "name": "Big Chair"}))

    def test_pick_stops_dedupes_ranks_and_orders_along_the_route(self):
        line = [xy(x, 0) for x in range(0, 20001, 500)]
        el = lambda x, tags, **kw: {"type": "node", "lon": xy(x, 100)[0], "lat": xy(x, 100)[1], "tags": tags, **kw}
        big = {"minlon": xy(14000, 0)[0], "minlat": xy(0, 50)[1], "maxlon": xy(16000, 0)[0], "maxlat": xy(0, 2000)[1]}
        tiny = {"minlon": xy(5000, 0)[0], "minlat": xy(0, 50)[1], "maxlon": xy(5050, 0)[0], "maxlat": xy(0, 100)[1]}
        els = [el(18000, {"leisure": "marina", "name": "Highport Marina"}),
               el(2000, {"tourism": "viewpoint"}), el(3000, {"tourism": "viewpoint"}),
               {"type": "way", "bounds": big, "tags": {"natural": "water", "water": "reservoir", "name": "Lake Texoma"}},
               {"type": "relation", "bounds": big, "tags": {"natural": "water", "water": "reservoir", "name": "Lake Texoma"}},
               {"type": "way", "bounds": tiny, "tags": {"natural": "water", "water": "lake", "name": "Duck Lake"}},
               el(10000, {"leisure": "park", "name": "Eisenhower State Park"}),
               el(11000, {"leisure": "park", "name": "City Park"})]
        self.assertEqual(B.pick_stops(els, line), ["a viewpoint", "Eisenhower State Park", "Lake Texoma", "Highport Marina"])
        self.assertEqual(B.pick_stops(els, line, limit=2), ["Eisenhower State Park", "Lake Texoma"])
        self.assertEqual(B.pick_stops([], line), [])

    def test_stops_along_asks_overpass_once_and_survives_failures(self):
        line = [xy(x, 0) for x in range(0, 300001, 200)]  # 300 km
        calls = []

        def fetch(url, body=None):
            calls.append(url)
            return {"elements": [{"type": "node", "lat": 34.5, "lon": -97.1, "tags": {"tourism": "viewpoint"}}]}
        self.assertEqual(B.stops_along(line, fetch, log=lambda *_: None), ["a viewpoint"])
        self.assertEqual(len(calls), 1)
        self.assertLess(len(calls[0]), 9000)  # the route line is thinned so the URL stays short
        self.assertIn("is_in", urllib.parse.unquote(calls[0]))
        logged = []
        self.assertIsNone(B.stops_along(line, lambda u, b=None: {"routes": []}, log=logged.append, retry_s=0))
        self.assertTrue(logged)

    def test_scenery_none_when_nobody_answers(self):
        B._scenery_cache.clear()

        def fetch(url, body=None):
            raise RuntimeError("HTTP 502")
        logged = []
        self.assertIsNone(B.scenery([-94.64, 34.47], fetch, log=logged.append))
        self.assertTrue(any("curves only" in m for m in logged))
        B._scenery_cache.clear()

    def test_uturn_on_a_divided_road_and_side_street_counts_once_from_the_outer_junction(self):
        # East 5 km, turn north 300 m up the westbound carriageway, U-turn, back down the other one (25 m over),
        # then on east. The stop sits at the top.
        side = path([(5000, 0, 50), (0, 300, 6), (25, 0, 1), (0, -300, 6), (3000, 0, 30), (0, 3000, 30), (-8025, 0, 80), (0, -3000, 30)])
        found = B.uturns(side, [])
        self.assertEqual(len(found), 1, found)
        stop = [START[0] + 5000 * DLNG, START[1] + 300 * DLAT]
        moves, kept = B._uturn_moves([list(START), stop, list(START)], (side, [], B.line_length(side), 0, []))
        self.assertTrue(self._near(moves[1], [START[0] + 5000 * DLNG, START[1]], 100), moves)

    def test_start_facing_the_wrong_way_moves_the_start(self):
        wrong = path([(-400, 0, 8), (400, 0, 8), (5000, 0, 50), (0, 3000, 30), (-5000, 0, 50), (0, -3000, 30)])
        v1 = [START[0] + 5000 * DLNG, START[1] + 3000 * DLAT]
        out, asked = self._rule([list(START), v1, list(START)], tt_route(wrong), lambda p: tt_route(self.CLEAN()))
        self.assertGreater(asked[0][0][0], START[0])  # new start is east of the old one, past the turnaround
        self.assertTrue(self._near(asked[0][0], START))

    def test_fuel_along_orders_stations_and_skips_far_detours(self):
        coords = path([(10000, 0, 100)])  # 10 km due east
        seen = {}
        calls = []

        def fetch(url, body=None):
            seen["url"], seen["body"] = url, body
            calls.append(body)
            st = lambda m, dy, name, town, detour: {"poi": {"name": name}, "address": {"municipality": town},
                                                     "position": {"lat": START[1] + dy * DLAT, "lon": START[0] + m * DLNG},
                                                     "detourTime": detour}
            return {"results": [st(8000, 30, "Valero", "Antlers", 40), st(2000, -20, "Shell", "Davis", 10),
                                st(5000, 900, "Far Away Gas", "Elsewhere", 900)]}

        out = B.fuel_along(coords, "KEY", fetch, log=lambda *_: None)
        self.assertIn("searchAlongRoute", seen["url"])
        self.assertIn("categorySet=7311", seen["url"])
        self.assertIn("spreadingMode=plan", seen["url"])
        self.assertEqual(len(calls), 2)  # two open halves, not the loop whole
        first, second = ([p["lon"] for p in c["route"]["points"]] for c in calls)
        self.assertLess(max(first), START[0] + 5500 * DLNG)
        self.assertGreater(min(second), START[0] + 4500 * DLNG)
        self.assertGreater(len(seen["body"]["route"]["points"]), 10)
        self.assertEqual([(f["name"], f["town"]) for f in out], [("Shell", "Davis"), ("Valero", "Antlers")])
        self.assertAlmostEqual(out[0]["atM"], 2000, delta=60)
        self.assertAlmostEqual(out[1]["atM"], 8000, delta=60)

    def test_fuel_along_returns_none_when_search_fails(self):
        def fetch(url, body=None):
            raise RuntimeError("HTTP 403")
        self.assertIsNone(B.fuel_along(path([(5000, 0, 50)]), "KEY", fetch, log=lambda *_: None))

    def test_food_along_asks_about_the_middle_and_ranks_local_places_first(self):
        coords = path([(100000, 0, 400)])  # 100 km due east
        seen = {}

        def fetch(url, body=None):
            seen["url"], seen["body"] = url, body
            place = lambda m, name, poi=None: {"poi": {"name": name, **(poi or {})}, "address": {"municipality": "Sulphur"},
                                               "position": {"lat": START[1], "lon": START[0] + m * DLNG}, "detourTime": 30}
            return {"results": [place(50000, "Sonic Drive-In", {"categories": ["fast food", "restaurant"]}),
                                place(52000, "Applebee's", {"brands": [{"name": "Applebee's"}]}),
                                place(60000, "Smokey's BBQ", {"categories": ["restaurant"]})]}

        out = B.food_along(coords, 2 * 3600, "KEY", fetch, log=lambda *_: None)
        self.assertIn("categorySet=7315", seen["url"])
        lngs = [p["lon"] for p in seen["body"]["route"]["points"]]
        self.assertGreater(min(lngs), START[0] + 15000 * DLNG)  # only the middle of the drive is sent
        self.assertLess(max(lngs), START[0] + 85000 * DLNG)
        self.assertEqual([(f["name"], f["tier"]) for f in out], [("Sonic Drive-In", 2), ("Applebee's", 1), ("Smokey's BBQ", 0)])
        self.assertEqual(B.food_along(coords, 50 * 60, "KEY", fetch, log=lambda *_: None), [])  # short drive: no request

    def test_pit_stops_last_gas_before_a_long_gap_and_food_about_halfway(self):
        mi = 1609.344
        rd = {"coords": [], "lengthM": round(100 * mi), "timeS": 100 * 60,  # a mile a minute
              "fuel": [{"name": "Shell", "town": "Davis", "atM": round(5 * mi), "detourS": 20},
                       {"name": "Valero", "town": "Sulphur", "atM": round(10 * mi), "detourS": 40},
                       {"name": "Kwik", "town": "Ada", "atM": round(70 * mi), "detourS": 10}],
              "food": [{"name": "Sonic", "town": "Mill Creek", "atM": round(50 * mi), "detourS": 10, "tier": 2},
                       {"name": "Smokey's BBQ", "town": "Ada", "atM": round(62 * mi), "detourS": 60, "tier": 0},
                       {"name": "Early Diner", "town": "Davis", "atM": round(12 * mi), "detourS": 0, "tier": 0}]}
        stops = B.pit_stops(rd)
        self.assertEqual([(p["kind"], p["name"]) for p in stops], [("gas", "Valero"), ("food", "Smokey's BBQ")])
        self.assertAlmostEqual(stops[0]["gapM"], 60 * mi, delta=2)
        self.assertEqual(stops[0]["gapS"], 3600)
        # gas every 20 mi and no food in the middle: nothing to say
        rd["fuel"] = [{"name": "G", "town": "", "atM": round(m * mi), "detourS": 0} for m in (0, 20, 40, 60, 80)]
        rd["food"] = [{"name": "Early Diner", "town": "Davis", "atM": round(12 * mi), "detourS": 0, "tier": 0}]
        self.assertEqual(B.pit_stops(rd), [])
        # a slow road: 30 mi that takes 50 min still counts
        rd.update(lengthM=round(40 * mi), timeS=round(40 * 100),
                  fuel=[{"name": "G", "town": "", "atM": round(10 * mi), "detourS": 0}], food=[])
        self.assertEqual([p["kind"] for p in B.pit_stops(rd)], ["gas"])

    def test_fill_pit_stops_from_saved_routes_without_rerouting(self):
        with TempRepo():
            coords = path([(100000, 0, 400)])
            loops = [{"id": "loop-a", "start": list(START), "via": [], "routeBuilt": True},
                     {"id": "loop-b", "start": list(START), "via": [], "routeBuilt": True}]
            for l in loops:
                l["buildKey"] = B.build_key(l)
            B.ROUTES_DIR.mkdir(parents=True)
            (B.ROUTES_DIR / "loop-a.json").write_text(json.dumps({"id": "loop-a", "coords": coords, "lengthM": 100000, "timeS": 5400}))
            (B.ROUTES_DIR / "loop-b.json").write_text(json.dumps({"id": "loop-b", "coords": coords, "food": []}))  # done already
            urls = []

            def fetch(url, body=None):
                urls.append(url)
                at = 10000 if "7311" in url else 50000
                return {"results": [{"poi": {"name": "Valero" if "7311" in url else "Smokey's BBQ"}, "address": {"municipality": "Ada"},
                                     "position": {"lat": START[1], "lon": START[0] + at * DLNG}, "detourTime": 30}]}

            self.assertEqual(B.fill_pit_stops(loops, "KEY", fetch, log=lambda *_: None), (1, 3))
            self.assertEqual(len(urls), 3)
            rd = json.loads((B.ROUTES_DIR / "loop-a.json").read_text())
            self.assertEqual([(p["kind"], p["name"]) for p in rd["pitStops"]], [("gas", "Valero"), ("food", "Smokey's BBQ")])
            self.assertEqual(len(rd["fuel"]), 1)  # same station from both halves counts once
            self.assertEqual(B.fill_pit_stops(loops, "KEY", fetch, log=lambda *_: None), (0, 0))

    def test_twisty_score_curves_beat_corners(self):
        # A wiggly road (sine wave, 300 m wavelength) vs a stair-step of right-angle corners.
        wiggle = [[START[0] + i * 10 * DLNG, START[1] + 40 * math.sin(i * 10 / 300 * 2 * math.pi) * DLAT] for i in range(1000)]
        stairs = path([(500, 0, 25), (0, 500, 25)] * 10)
        straight = path([(10000, 0, 400)])
        self.assertEqual(B.twisty_score(straight), 1)
        self.assertEqual(B.twisty_score(stairs), 1)
        self.assertGreaterEqual(B.twisty_score(wiggle), 4)
        # The same wiggles inside a town don't count.
        town = [{"sectionType": "URBAN", "startPointIndex": 0, "endPointIndex": 999}]
        self.assertLessEqual(B.twisty_score(wiggle + straight, town), 2)

    @staticmethod
    def wiggle(length_m, x0=0, y0=0):
        return [[START[0] + (x0 + x) * DLNG, START[1] + (y0 + 40 * math.sin(x / 400 * 2 * math.pi)) * DLAT] for x in range(0, length_m + 1, 10)]

    def test_drive_curves_one_twisty_bit_cannot_carry_a_straight_drive(self):
        even = B.drive_curves(self.wiggle(16000))
        self.assertEqual(even[0], 5)
        self.assertAlmostEqual(even[1], B.MILE_CAP_DEG, delta=12)  # every mile is at the limit
        box = self.wiggle(3200) + [[START[0] + x * DLNG, START[1]] for x in range(3300, 32000, 100)]
        self.assertGreaterEqual(B.bend_per_mile(box), 35)  # the plain average still calls it curvy
        self.assertEqual(B.drive_curves(box)[0], 1)
        self.assertLess(B.drive_curves(box)[2], 3.2)

    def test_drive_curves_camps_count_a_quarter_and_town_and_repeats_not_at_all(self):
        road = self.wiggle(16000)
        full = B.drive_curves(road)
        total = B.line_length(road)
        raw = B.bend_per_mile(road)
        camp = B.drive_curves(road, camps=[[0, total]])
        self.assertAlmostEqual(camp[1], min(raw * B.CAMP_WEIGHT, B.MILE_CAP_DEG), delta=8)
        back = B.drive_curves(road, repeats=[[total / 2, total]])
        self.assertAlmostEqual(back[1], full[1] / 2, delta=8)
        self.assertAlmostEqual(back[2], full[2] / 2, delta=0.6)
        mixed = road + [[START[0] + x * DLNG, START[1]] for x in range(16100, 26000, 100)]
        self.assertLess(B.drive_curves(mixed, urban=[[0, total]])[1], 5)  # bends in town don't count
        half = B.drive_curves(road, urban=[[0, total / 2]])
        self.assertAlmostEqual(half[1], full[1] / 2, delta=8)  # ...but town miles still count as part of the drive

    def test_campground_roads_are_found_but_highways_are_not(self):
        line = path([(20000, 0, 200)])
        camp = lambda x, **t: {"type": "node", "lon": xy(x, 100)[0], "lat": xy(x, 100)[1], "tags": {"tourism": "camp_site", **t}}
        turns = [{"d": 4000, "roads": ["Park Rd-20"]}, {"d": 8000, "roads": ["FM-84"]}, {"d": 14000, "street": "Lake Rd"}]
        boxes = B.camp_boxes([camp(x) for x in (4500, 5500, 6500, 9000, 10000, 18000)] + [camp(15000, backcountry="yes")])
        spans = B.camp_spans(line, turns, boxes)
        self.assertEqual(len(spans), 2, spans)
        self.assertEqual(spans[0], [4000, 8000])               # mostly campsites: the whole park road
        self.assertAlmostEqual(spans[1][0], 17600, delta=80)   # one site on a long road: just the bit beside it
        self.assertAlmostEqual(spans[1][1], 18400, delta=80)
        mobile = {"type": "way", "bounds": {"minlon": START[0], "minlat": START[1], "maxlon": START[0] + .01, "maxlat": START[1] + .01},
                  "tags": {"tourism": "caravan_site", "name": "Anna Mobile Home Park"}}
        self.assertEqual(B.camp_boxes([mobile]), [])

    def test_limits_are_dropped_on_campground_roads(self):
        self.assertEqual(B.outside([[0, 1000, 60], [1000, 3000, 70]], [[500, 2000]]), [[0, 500, 60], [2000, 3000, 70]])

    def test_old_ratings_are_rescored_from_the_saved_route_once(self):
        with TempRepo():
            road = self.wiggle(16000)
            loop = {"id": "loop-a", "start": list(START), "via": [], "routeBuilt": True, "twisty": 2}
            loop["buildKey"] = B.build_key(loop)
            B.ROUTES_DIR.mkdir(parents=True)
            f = B.ROUTES_DIR / "loop-a.json"
            f.write_text(json.dumps({"id": "loop-a", "coords": road, "instructions": [], "spurs": [], "limits": [[0, 16000, 55]]}))
            calls, down = [], [True]

            def fetch(url, body=None):
                calls.append(url)
                if "interpreter" in url:
                    if down[0]:
                        raise RuntimeError("busy")
                    return {"elements": []}
                self.assertTrue(body["supportingPoints"])
                return tt_route(road, sections=[{"sectionType": "URBAN", "startPointIndex": 0, "endPointIndex": 100}])
            quiet = lambda *_: None
            self.assertEqual(B.fill_curves([loop], "KEY", fetch, quiet), (0, 1))
            self.assertEqual(loop["twisty"], 2)  # couldn't ask about campgrounds: the old rating stays
            down[0] = False
            self.assertEqual(B.fill_curves([loop], "KEY", fetch, quiet), (1, 0))  # the town answer was saved
            self.assertEqual((loop["twisty"], loop["curvesKey"]), (5, B.CURVES_VERSION))
            saved = json.loads(f.read_text())
            self.assertEqual(saved["camps"], [])
            self.assertAlmostEqual(saved["town"][0][1], B.line_length(road[:101]), delta=60)
            seen = len(calls)
            self.assertEqual(B.fill_curves([loop], "KEY", fetch, quiet), (0, 0))
            self.assertEqual(len(calls), seen)

    def test_town_lookup_tries_pins_when_the_line_is_not_retraced(self):
        road, quiet = self.wiggle(16000), lambda *_: None
        bodies = []

        def fetch(url, body=None):
            bodies.append(body)
            return tt_route(path([(16000, 9000, 50)]) if body else road, sections=[{"sectionType": "URBAN", "startPointIndex": 0, "endPointIndex": 100}])
        spans, used = B.ask_town_spans(road, "KEY", fetch, quiet)
        self.assertEqual((len(spans), used, bool(bodies[0]), bodies[1]), (1, 2, True, None))
        self.assertEqual(B.ask_town_spans(road, "KEY", lambda url, body=None: tt_route(path([(16000, 9000, 50)])), quiet), (None, 3))

    def test_speed_limits_in_mph_merged_by_stretch(self):
        coords = path([(5000, 0, 50)])  # 100 m between points
        secs = [{"sectionType": "SPEED_LIMIT", "startPointIndex": 0, "endPointIndex": 10, "maxSpeedLimitInKmh": 56},
                {"sectionType": "SPEED_LIMIT", "startPointIndex": 10, "endPointIndex": 30, "maxSpeedLimitInKmh": 105},
                {"sectionType": "SPEED_LIMIT", "startPointIndex": 30, "endPointIndex": 50, "maxSpeedLimitInKmh": 105},
                {"sectionType": "URBAN", "startPointIndex": 0, "endPointIndex": 5}]
        lim = B.speed_limits(secs, coords)
        self.assertEqual([l[2] for l in lim], [35, 65])
        self.assertAlmostEqual(lim[0][1], 1000, delta=20)
        self.assertAlmostEqual(lim[1][0], 1000, delta=20)
        self.assertAlmostEqual(lim[1][1], 5000, delta=20)
        self.assertEqual(B.speed_limits([], coords), [])

    def test_section_warnings(self):
        coords = path([(5000, 0, 50)])
        w = B.section_warnings([{"sectionType": "TOLL_ROAD", "startPointIndex": 10, "endPointIndex": 30}], coords)
        self.assertEqual(w, ["uses ~2.0 km of toll road"])


class JogTests(unittest.TestCase):
    """The route leaving a road to loop round a block and coming straight back to it."""

    @staticmethod
    def jogged():
        # East 15 km, then up a side street, along and back down to the same road 100 m on, then east 15 km.
        return path([(15000, 0, 150), (0, 300, 12), (100, 0, 4), (0, -300, 12), (15000, 0, 150)])

    def test_jog_found(self):
        js = B.jogs(self.jogged())
        self.assertEqual(len(js), 1)
        a, z = js[0]
        self.assertAlmostEqual(a, 15000, delta=200)
        self.assertAlmostEqual(z, 15700, delta=200)
        self.assertEqual(B.jogs(path([(30000, 0, 300)])), [])

    def test_loop_round_a_private_drive_is_a_jog(self):
        # North 15 km, a 90 m loop round a drive off the road back to the same spot, then on north (Weston, Chicken St).
        coords = path([(0, 15000, 150), (25, 0, 1), (0, 20, 1), (-25, 0, 1), (0, -20, 1), (0, 15000, 150)])
        js = B.jogs(coords)
        self.assertEqual(len(js), 1)
        self.assertAlmostEqual(js[0][0], 15000, delta=100)

    def test_out_and_back_is_not_also_a_jog(self):
        found = B.uturns(synthetic_points(), [])
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0].get("jog"))

    def test_stop_in_a_jog_moves_onto_the_road(self):
        coords = self.jogged()
        stop = [START[0] + 15050 * DLNG, START[1] + 300 * DLAT]  # the pin at the top of the block
        pts = [list(START), stop, coords[-1]]
        parsed = B.parse_route(tt_route(coords)["routes"][0])
        moves, kept = B._uturn_moves(pts, parsed)
        self.assertIn(1, moves)
        self.assertLess(abs(moves[1][1] - START[1]) / DLAT, 5)  # back on the main road
        self.assertEqual(B._jog_pins(pts, parsed), [])  # explained by the stop: no extra pin

    def test_unexplained_jog_gets_a_pin_on_the_road(self):
        coords = self.jogged()
        far = [START[0] + 25000 * DLNG, START[1]]
        pts = [list(START), far, coords[-1]]
        parsed = B.parse_route(tt_route(coords)["routes"][0])
        pins = B._jog_pins(pts, parsed)
        self.assertEqual(len(pins), 1)
        at, pin = pins[0]
        self.assertEqual(at, 1)  # before the stop at 25 km
        self.assertLess(abs(pin[1] - START[1]) / DLAT, 5)
        self.assertAlmostEqual((pin[0] - START[0]) / DLNG, 15050, delta=150)

        asked = []
        straight = path([(30100, 0, 301)])
        def ask(trial):
            asked.append(trial)
            return tt_route(straight)["routes"][0]
        best = B.avoid_uturns(pts, parsed, ask, log=lambda *_: None)
        self.assertEqual(len(asked[0]), 4)  # the pin went in
        self.assertEqual(B.jogs(best[0]), [])

    def test_small_pull_in_is_a_jog(self):
        # Off the road into a lot or side street, round and straight back on 20 m further along.
        coords = path([(10000, 0, 100), (0, 100, 4), (20, 0, 1), (0, -100, 4), (10000, 0, 100)])
        js = B.jogs(coords)
        self.assertEqual(len(js), 1)
        self.assertLess(js[0][1] - js[0][0], 400)

    def test_cul_de_sac_pull_in_moves_the_stop(self):
        # 120 m up a cul-de-sac, round the bulb, back out the way you came.
        bulb = [[START[0] + 10000 * DLNG + 25 * math.sin(a / 12 * 2 * math.pi) * DLNG,
                 START[1] + 145 * DLAT - 25 * math.cos(a / 12 * 2 * math.pi) * DLAT] for a in range(13)]
        coords = path([(10000, 0, 100), (0, 120, 6)]) + bulb[1:] + path([(0, -120, 6), (10000, 0, 100)], start=bulb[-1])[1:]
        stop = [START[0] + 10000 * DLNG, START[1] + 160 * DLAT]
        pts = [list(START), stop, coords[-1]]
        parsed = B.parse_route(tt_route(coords)["routes"][0])
        self.assertTrue(B.uturns(coords, []))
        moves, _ = B._uturn_moves(pts, parsed)
        self.assertIn(1, moves)
        self.assertLess(abs(moves[1][1] - START[1]) / DLAT, 5)  # on the main road

    def test_roundabout_back_counts_as_a_u_turn(self):
        coords = path([(20000, 0, 200)])
        found = B.uturns(coords, [{"d": 9000, "maneuver": "ROUNDABOUT_BACK", "msg": "At the roundabout go back"}])
        self.assertEqual([u["tipM"] for u in found], [9000])

    def test_out_and_back_in_pieces_is_one(self):
        # North 3 km, 1 km of it on a parallel street 60 m over, to a dead end; back south on the main road.
        out = path([(0, 1000, 10), (60, 0, 2), (0, 1000, 10), (-60, 0, 2), (0, 1000, 10)])
        back = path([(0, -3000, 30)], start=out[-1])[1:]
        coords = path([(-5000, 0, 50)], start=(START[0] + 5000 * DLNG, START[1]))[:-1] + out + back + path([(5000, 0, 50)])[1:]
        spurs = B.find_spurs(coords, (), near_m=35.0, min_gap_m=200.0, min_len_m=50.0)
        self.assertEqual(len(spurs), 1)
        tip = B.point_along(coords, spurs[0]["tipM"])
        self.assertAlmostEqual((tip[1] - START[1]) / DLAT, 3000, delta=150)

    def test_two_separate_reused_roads_stay_separate(self):
        # East 1 km on a road, away north and round to 5 km along it, east 1 km more, back west over that
        # 1 km, away south and round, then back west over the first 1 km. Two out-and-backs 4 km apart.
        coords = path([(1000, 0, 10), (0, 3000, 30), (4000, 0, 40), (0, -3000, 30), (1000, 0, 10),
                       (0, 300, 3), (0, -300, 3), (-1000, 0, 10), (0, -3000, 30), (-4000, 0, 40),
                       (0, 3000, 30), (-1000, 0, 10)])
        spurs = B.find_spurs(coords, (), near_m=35.0, min_gap_m=200.0, min_len_m=50.0)
        self.assertGreaterEqual(len(spurs), 2)
        self.assertTrue(all(s["lengthM"] < 2000 for s in spurs))

    def test_lollipop_tip_is_its_loop(self):
        # Out 6 km east, round a 1 km square, back the same 6 km: the far end is the square, not mid-road.
        coords = path([(6000, 0, 60), (500, 0, 5), (0, 500, 5), (-500, 0, 5), (0, -500, 5), (-6000, 0, 60)])
        found = B.uturns(coords, [])
        self.assertEqual(len(found), 1)
        tip = B.point_along(coords, found[0]["tipM"])
        self.assertGreater((tip[0] - START[0]) / DLNG, 5800)

    def test_isolated_bends_are_not_curvy(self):
        # A straight road with one 30-degree dogleg every 1.5 km: bends, but never one after another.
        moves = []
        for _ in range(10):
            moves += [(1500, 0, 15), (200, 115, 4), (200, -115, 4)]
        self.assertEqual(B.twisty_score(path(moves)), 1)


class StretchTests(unittest.TestCase):
    def _stretch(self, **kw):
        return {"id": "stretch-t", "kind": "stretch", "isLoop": False, "name": "T", "startName": "A", "endName": "B",
                "start": list(START), "end": [START[0] + 0.2, START[1]], "via": [[START[0] + 0.05, START[1]], [START[0] + 0.15, START[1]]],
                "approachMin": None, "loopMin": 0, "loopMi": 0, **kw}

    def test_reversed_stretch_swaps_ends_and_renumbers_choices(self):
        r = B.reversed_stretch(self._stretch(keepOutAndBack=[1], cutOutAndBack=[2]))
        self.assertEqual(r["start"], [START[0] + 0.2, START[1]])
        self.assertEqual(r["via"][0], [START[0] + 0.15, START[1]])
        self.assertEqual((r["keepOutAndBack"], r["cutOutAndBack"]), ([2], [1]))

    def _build(self, coords, home=None):
        calls = []

        def fetch(url, body=None):
            calls.append(url)
            if "routeType=fastest" in url:
                return {"routes": [{"summary": {"lengthInMeters": 50000, "travelTimeInSeconds": 1800}}]}
            return tt_route(coords)
        loop = self._stretch()
        with mock.patch.object(B, "drive_curves", return_value=(5, 70.0, 8.0)):
            rd, warn = B.build_one(loop, "KEY", home=home, extra={}, fetch=fetch, log=lambda *_: None)
        return loop, rd, warn, calls

    def test_builds_both_ways_without_gas_or_no_repeat(self):
        road = path([(20000, 0, 200)])  # 20 km at 15 m/s = 22 min
        loop, rd, warn, calls = self._build(road, home=[-96.80, 32.78])
        thrilling = [u for u in calls if "routeType=thrilling" in u]
        self.assertEqual(len(thrilling), 2, thrilling)  # one each way, no "don't reuse roads" pass
        self.assertNotIn("alreadyUsedRoads", "".join(calls))
        self.assertFalse(any("searchAlongRoute" in u for u in calls))
        self.assertIn("34.500000,-97.120000:", thrilling[0])            # forward starts at A
        self.assertTrue(thrilling[1].split("/json")[0].endswith("34.500000,-97.120000"))  # back ends at A
        self.assertEqual(rd["reverse"]["id"], "stretch-t-rev")
        self.assertEqual(rd["instructions"][-1]["msg"], "End of the stretch.")
        self.assertEqual((loop["approachMin"], loop["approachEndMin"]), (30, 30))
        self.assertTrue(loop["qualifies"], warn)

    def test_short_or_straight_stretches_do_not_qualify(self):
        loop, rd, warn, _ = self._build(path([(5000, 0, 50)]))  # ~6 min
        self.assertFalse(loop["qualifies"])
        self.assertTrue(any("needs 15+" in w for w in warn), warn)
        calls = []

        def fetch(url, body=None):
            return tt_route(path([(20000, 0, 200)]))
        loop = self._stretch()
        with mock.patch.object(B, "drive_curves", return_value=(3, 35.0, 4.0)):
            _, warn = B.build_one(loop, "KEY", home=None, extra={}, fetch=fetch, log=lambda *_: None)
        self.assertFalse(loop["qualifies"])
        self.assertTrue(any("Curves 3" in w for w in warn), warn)

    def test_main_writes_the_other_direction(self):
        with TempRepo():
            doc = {"version": 1, "loops": [{**self._stretch(), "order": 1}]}
            B.LOOPS_FILE.write_text(json.dumps(doc))
            import os
            os.environ["TOMTOM_KEY"] = "KEY"
            B.main(["--pending"], fetch=lambda url, body=None: tt_route(path([(20000, 0, 200)])))
            self.assertTrue((B.ROUTES_DIR / "stretch-t.json").exists())
            self.assertTrue((B.ROUTES_DIR / "stretch-t-rev.json").exists())
            self.assertNotIn("reverse", json.loads((B.ROUTES_DIR / "stretch-t.json").read_text()))
            built = json.loads(B.LOOPS_FILE.read_text())["loops"][0]
            self.assertFalse(B.needs_build(built))
            (B.ROUTES_DIR / "stretch-t-rev.json").unlink()
            self.assertTrue(B.needs_build(built))


class GpxTests(unittest.TestCase):
    def test_parse_track_and_route_gpx(self):
        pts = path([(3000, 0, 30)])
        name, c = B.parse_gpx(gpx_text(pts))
        self.assertEqual(name, "Wichita Hills Twisties")
        self.assertEqual(len(c), 31)
        self.assertAlmostEqual(c[0][0], START[0], places=5)
        name, c = B.parse_gpx(gpx_text(pts, "Route only", kind="rte"))
        self.assertEqual((name, len(c)), ("Route only", 31))
        with self.assertRaises(ValueError):
            B.parse_gpx('<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg><trkpt lat="1" lon="2"/></trkseg></trk></gpx>')

    def test_fidelity(self):
        a = path([(5000, 0, 50), (0, 3000, 30)])
        self.assertGreater(B.fidelity(a, a), 0.99)
        shifted = [[x + 300 * DLNG, y + 300 * DLAT] for x, y in a]
        self.assertLess(B.fidelity(a, shifted), 0.2)
        shortcut = path([(5000, 3000, 60)])  # diagonal instead of the L
        self.assertLess(B.fidelity(a, shortcut), 0.5)

    def test_import_inbox_creates_loop_and_moves_file(self):
        with TempRepo() as repo:
            loop_pts = path([(4000, 0, 40), (0, 4000, 40), (-4000, 0, 40), (0, -3990, 40)])
            (repo.dir / "gpx-inbox" / "twisties.gpx").write_text(gpx_text(loop_pts))
            (repo.dir / "gpx-inbox" / "broken.gpx").write_text("<gpx><oops")
            doc = {"loops": [{"id": "loop-wichita-hills-twisties", "order": 4, "start": [0, 0], "via": []}]}

            def fetch(url, body=None):
                self.assertIn("reverseGeocode/34.500000,-97.120000", url)
                return {"addresses": [{"address": {"municipality": "Davis", "countrySubdivision": "OK"}}]}

            logs = []
            ids = B.import_inbox(doc, "KEY", fetch, log=logs.append)
            self.assertEqual(ids, ["loop-wichita-hills-twisties-2"])
            loop = doc["loops"][-1]
            self.assertEqual((loop["name"], loop["startName"], loop["isLoop"], loop["order"]),
                             ("Wichita Hills Twisties", "Davis, OK", True, 5))
            self.assertEqual(loop["gpx"], "data/gpx/loop-wichita-hills-twisties-2.gpx")
            self.assertTrue((repo.dir / loop["gpx"]).exists())
            self.assertFalse((repo.dir / "gpx-inbox" / "twisties.gpx").exists())
            self.assertTrue((repo.dir / "gpx-inbox" / "broken.gpx").exists())  # bad file left alone
            self.assertTrue(any("skipped broken.gpx" in l for l in logs))
            self.assertTrue(1 <= len(loop["via"]) <= 4)

    def _gpx_loop(self, repo, pts):
        (repo.dir / "data" / "gpx").mkdir(parents=True, exist_ok=True)
        (repo.dir / "data" / "gpx" / "g.gpx").write_text(gpx_text(pts))
        return {"id": "g", "start": pts[0], "via": [], "gpx": "data/gpx/g.gpx", "isLoop": True, "approachMin": None}

    def test_gpx_reconstruction_used_when_it_matches(self):
        with TempRepo() as repo:
            pts = path([(4000, 0, 40), (0, 4000, 40), (-4000, 0, 40), (0, -4000, 40)])
            loop = self._gpx_loop(repo, pts)
            calls = []

            def fetch(url, body=None):
                if "searchAlongRoute" in url:
                    return {"results": []}
                if "interpreter" in url:  # Overpass: stops along the way
                    return {"elements": []}
                calls.append((url, body))
                return tt_route(pts)

            rd, warn = B.build_one(loop, "KEY", None, {}, fetch=fetch, log=lambda *_: None)
            self.assertEqual(len(calls), 1)
            self.assertIn("supportingPoints", calls[0][1])
            self.assertNotIn("avoid=", calls[0][0])
            self.assertIn("routeType=fastest&", calls[0][0])  # follow the GPX as drawn; tolls are reported instead
            self.assertGreaterEqual(loop["gpxMatch"], 0.95)
            self.assertEqual(rd["instructions"][-1]["msg"], "Loop complete. You're back at the start.")
            self.assertEqual(warn, [])
            self.assertFalse(B.needs_build({**loop, "routeBuilt": True}) and (repo.dir / "data/routes/g.json").exists())

    def test_gpx_falls_back_to_via_points_when_reconstruction_shortcuts(self):
        with TempRepo() as repo:
            pts = path([(4000, 0, 40), (0, 4000, 40), (-4000, 0, 40), (0, -4000, 40)])
            loop = self._gpx_loop(repo, pts)
            calls = []

            def fetch(url, body=None):
                if "searchAlongRoute" in url:
                    return {"results": []}
                if "interpreter" in url:  # Overpass: stops along the way
                    return {"elements": []}
                calls.append((url, body))
                if body:  # reconstruction cuts the corner badly
                    return tt_route(path([(4000, 4000, 60), (-4000, -4000, 60)]))
                return tt_route(pts)

            B.build_one(loop, "KEY", None, {}, fetch=fetch, log=lambda *_: None)
            self.assertEqual(len(calls), 2)
            self.assertIsNone(calls[1][1])
            self.assertGreater(calls[1][0].count(":"), 3)  # origin + via points + destination
            self.assertGreaterEqual(loop["gpxMatch"], 0.95)

    def test_gpx_warns_when_nothing_matches(self):
        with TempRepo() as repo:
            pts = path([(4000, 0, 40), (0, 4000, 40), (-4000, 0, 40), (0, -4000, 40)])
            loop = self._gpx_loop(repo, pts)

            def fetch(url, body=None):
                if "searchAlongRoute" in url:
                    return {"results": []}
                if body:
                    raise RuntimeError("HTTP 400: supportingPoints not allowed")
                return tt_route(path([(4000, 4000, 60), (-4000, -4000, 60)]))

            _, warn = B.build_one(loop, "KEY", None, {}, fetch=fetch, log=lambda *_: None)
            self.assertTrue(any("matches your GPX" in w for w in warn), warn)

    def test_main_pending_imports_and_builds_only_whats_needed(self):
        with TempRepo() as repo:
            pts = path([(4000, 0, 40), (0, 4000, 40), (-4000, 0, 40), (0, -4000, 40)])
            (repo.dir / "gpx-inbox" / "Sunday Run.gpx").write_text(gpx_text(pts, name=""))
            doc = {"version": 1, "loops": [
                {"id": "loop-a", "order": 1, "name": "A", "startName": "Lucas", "start": list(START),
                 "via": [[-97.06, 34.49]], "approachMin": 29, "loopMin": 44, "loopMi": 24, "routeBuilt": False}]}
            B.LOOPS_FILE.write_text(json.dumps(doc))
            n = {"route": 0, "overpass": 0}

            def fetch(url, body=None):
                if "reverseGeocode" in url:
                    return {"addresses": [{"address": {"municipality": "Lucas", "countrySubdivision": "Texas"}}]}
                if "searchAlongRoute" in url:
                    return {"results": []}
                if "interpreter" in url:
                    n["overpass"] += 1
                    return {"elements": [{"type": "node", "lat": 34.5, "lon": -97.1, "tags": {"tourism": "viewpoint"}}]}
                n["route"] += 1
                return fake_response() if "thrilling" in url else tt_route(pts)

            import os
            os.environ["TOMTOM_KEY"] = "KEY"
            B.main(["--pending"], fetch=fetch)
            out = json.loads(B.LOOPS_FILE.read_text())
            ids = [l["id"] for l in out["loops"]]
            self.assertEqual(ids, ["loop-a", "loop-sunday-run"])
            self.assertEqual(out["loops"][1]["startName"], "Lucas")
            self.assertTrue(all(l["routeBuilt"] for l in out["loops"]))
            self.assertTrue((B.ROUTES_DIR / "loop-sunday-run.json").exists())
            first = n["route"]

            self.assertTrue(all(l["stops"] == ["a viewpoint"] for l in out["loops"]))
            asked = n["overpass"]

            B.main(["--pending"], fetch=fetch)  # nothing changed -> no requests
            self.assertEqual((n["route"], n["overpass"]), (first, asked))

            del out["loops"][1]["stops"]  # built before stops existed -> filled from the saved route, no TomTom
            B.LOOPS_FILE.write_text(json.dumps(out))
            B.main(["--pending"], fetch=fetch)
            self.assertEqual((n["route"], n["overpass"]), (first, asked + 1))
            out = json.loads(B.LOOPS_FILE.read_text())
            self.assertEqual(out["loops"][1]["stops"], ["a viewpoint"])

            out["loops"][0]["via"].append([-97.0, 34.45])  # edit a loop -> only it rebuilds
            B.LOOPS_FILE.write_text(json.dumps(out))
            B.main(["--pending"], fetch=fetch)
            self.assertEqual(n["route"], first + 3)  # as-is + no-repeat + one try at the U-turn


class DayTripTests(unittest.TestCase):
    """A drive marked dayTrip may run past LOOP_MAX (a whole day out), up to DAY_TRIP_MAX; nothing else may."""
    RD = {"spurs": []}

    def test_long_drive_warns_unless_it_is_a_day_trip(self):
        loop = {"id": "t", "loopMin": 300, "isLoop": False}
        self.assertTrue(any("outside 30-165" in w for w in B.limit_warnings(loop, self.RD)))
        self.assertEqual(B.limit_warnings({**loop, "dayTrip": True}, self.RD), [])

    def test_day_trip_still_has_a_ceiling(self):
        loop = {"id": "t", "loopMin": B.DAY_TRIP_MAX + 1, "isLoop": False, "dayTrip": True}
        self.assertTrue(any(f"outside 30-{B.DAY_TRIP_MAX}" in w for w in B.limit_warnings(loop, self.RD)))

    def test_one_way_day_trip_is_timed_from_home_at_both_ends(self):
        loop = {"id": "t", "dayTrip": True, "isLoop": False, "start": list(START), "end": [START[0] + 1, START[1]],
                "loopMin": 300, "warnings": []}
        calls = []
        self.assertTrue(B.retime(loop, "KEY", [-96.80, 32.78], ApproachTests.fastest(100, calls), log=lambda *_: None))
        self.assertEqual(len(calls), 2)
        self.assertEqual((loop["approachMin"], loop["approachEndMin"]), (100, 100))
        plain = {k: v for k, v in loop.items() if k not in ("dayTrip", "approachEndMin")}
        calls = []
        B.retime(plain, "KEY", [-96.80, 32.78], ApproachTests.fastest(100, calls), log=lambda *_: None)
        self.assertEqual(len(calls), 1)  # an ordinary one-way drive: start only, as before
        self.assertNotIn("approachEndMin", plain)

    def test_route_type_fastest_is_used_for_every_request_and_drops_windingness(self):
        loop = {"id": "t", "start": list(START), "via": [[START[0] + 0.05, START[1]]], "routeType": "fastest"}
        urls = []

        def fetch(url, body=None):
            urls.append(url)
            return fake_response()
        B.build_waypoint_loop(loop, "KEY", {"windingness": "high"}, fetch, log=lambda *_: None)
        self.assertTrue(urls)
        for u in urls:
            self.assertIn("routeType=fastest", u)
            self.assertNotIn("windingness", u)
        self.assertEqual(B.route_kind({"id": "t"}, {"windingness": "high"}), ("thrilling", {"windingness": "high"}))
        with self.assertRaises(ValueError):
            B.route_kind({"id": "t", "routeType": "shortest"}, {})

    def test_route_type_changes_the_build_key_only_when_set(self):
        loop = {"id": "t", "start": list(START), "via": []}
        self.assertEqual(B.build_key(loop), B.build_key({**loop, "dayTrip": True}))
        self.assertNotEqual(B.build_key(loop), B.build_key({**loop, "routeType": "fastest"}))
        self.assertNotEqual(B.build_key(loop), B.build_key({**loop, "allowMotorways": True}))

    def test_allow_repeats_skips_the_no_repeat_attempt(self):
        loop = {"id": "t", "start": list(START), "via": [[START[0] + 0.05, START[1]]]}
        for allow in (False, True):
            urls = []

            def fetch(url, body=None):
                urls.append(url)
                return fake_response()
            B.build_waypoint_loop({**loop, "allowRepeats": allow}, "KEY", {}, fetch, log=lambda *_: None)
            self.assertEqual(any("alreadyUsedRoads" in u for u in urls), not allow)
        self.assertNotEqual(B.build_key(loop), B.build_key({**loop, "allowRepeats": True}))

    def test_allow_motorways_drops_only_that_avoid(self):
        for allow, want in ((False, True), (True, False)):
            loop = {"id": "t", "start": list(START), "via": [[START[0] + 0.05, START[1]]], "allowMotorways": allow}
            urls = []

            def fetch(url, body=None):
                urls.append(url)
                return fake_response()
            B.build_waypoint_loop(loop, "KEY", {}, fetch, log=lambda *_: None)
            self.assertTrue(urls)
            for u in urls:
                self.assertIn("avoid=tollRoads", u)
                self.assertEqual("avoid=motorways" in u, want)


class ApproachTests(unittest.TestCase):
    """The drive from home to the start: toll roads allowed, re-timed without rerouting."""

    @staticmethod
    def fastest(minutes, calls):
        def fetch(url, body=None):
            calls.append(url)
            assert "routeType=fastest" in url and "tollRoads" not in url, url
            return {"routes": [{"summary": {"lengthInMeters": 50000, "travelTimeInSeconds": minutes * 60}}]}
        return fetch

    def test_retime_refreshes_the_stretch_bar_and_notes(self):
        loop = {"id": "stretch-t", "kind": "stretch", "start": list(START), "end": [START[0] + 0.2, START[1]],
                "approachMin": 100, "approachEndMin": 110, "loopMin": 20, "backMin": 21, "twisty": 5, "qualifies": False,
                "warnings": ["not shown in the app: 100 min from home (needs 90 or less)", "drives ~1.0 km out and back (via #1), kept: curvy road"]}
        calls = []
        self.assertTrue(B.retime(loop, "KEY", [-96.80, 32.78], self.fastest(70, calls), log=lambda *_: None))
        self.assertEqual(len(calls), 2)  # both ends, nothing rerouted
        self.assertEqual((loop["approachMin"], loop["approachEndMin"], loop["approachKey"]), (70, 70, B.APPROACH_VERSION))
        self.assertTrue(loop["qualifies"])
        self.assertEqual(loop["warnings"], ["drives ~1.0 km out and back (via #1), kept: curvy road"])

    def test_pending_retimes_old_drives_once_without_rebuilding(self):
        with TempRepo():
            loop = {"id": "loop-a", "order": 1, "name": "A", "startName": "A", "start": list(START), "via": [[-97.06, 34.49]],
                    "approachMin": 95, "loopMin": 44, "loopMi": 24, "routeBuilt": True, "stops": [], "curvesKey": B.CURVES_VERSION, "warnings": []}
            loop["buildKey"] = B.build_key(loop)
            B.ROUTES_DIR.mkdir(parents=True)
            (B.ROUTES_DIR / "loop-a.json").write_text(json.dumps({"id": "loop-a", "coords": [list(START)], "food": []}))
            B.LOOPS_FILE.write_text(json.dumps({"version": 1, "loops": [loop]}))
            import os
            os.environ["TOMTOM_KEY"] = "KEY"
            calls = []
            B.main(["--pending", "--home=-96.80,32.78"], fetch=self.fastest(60, calls))
            out = json.loads(B.LOOPS_FILE.read_text())["loops"][0]
            self.assertEqual((len(calls), out["approachMin"], out["approachKey"]), (1, 60, B.APPROACH_VERSION))
            B.main(["--pending", "--home=-96.80,32.78"], fetch=self.fastest(60, calls))  # up to date: no requests
            self.assertEqual(len(calls), 1)
            B.main(["--pending"], fetch=self.fastest(60, calls))  # no home: nothing to time
            self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
