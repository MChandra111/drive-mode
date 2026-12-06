"""Run with: python3 -m unittest discover tests"""
import json
import math
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_loops as B  # noqa: E402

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
        self.assertNotIn("avoid=motorways", calls[2][0])
        self.assertIn("routeType=fastest&", calls[2][0])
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

    def test_fuel_along_orders_stations_and_skips_far_detours(self):
        coords = path([(10000, 0, 100)])  # 10 km due east
        seen = {}

        def fetch(url, body=None):
            seen["url"], seen["body"] = url, body
            st = lambda m, dy, name, town, detour: {"poi": {"name": name}, "address": {"municipality": town},
                                                     "position": {"lat": START[1] + dy * DLAT, "lon": START[0] + m * DLNG},
                                                     "detourTime": detour}
            return {"results": [st(8000, 30, "Valero", "Antlers", 40), st(2000, -20, "Shell", "Davis", 10),
                                st(5000, 900, "Far Away Gas", "Elsewhere", 900)]}

        out = B.fuel_along(coords, "KEY", fetch, log=lambda *_: None)
        self.assertIn("searchAlongRoute", seen["url"])
        self.assertIn("categorySet=7311", seen["url"])
        self.assertGreater(len(seen["body"]["route"]["points"]), 10)
        self.assertEqual([(f["name"], f["town"]) for f in out], [("Shell", "Davis"), ("Valero", "Antlers")])
        self.assertAlmostEqual(out[0]["atM"], 2000, delta=60)
        self.assertAlmostEqual(out[1]["atM"], 8000, delta=60)

    def test_fuel_along_returns_none_when_search_fails(self):
        def fetch(url, body=None):
            raise RuntimeError("HTTP 403")
        self.assertIsNone(B.fuel_along(path([(5000, 0, 50)]), "KEY", fetch, log=lambda *_: None))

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
            n = {"route": 0}

            def fetch(url, body=None):
                if "reverseGeocode" in url:
                    return {"addresses": [{"address": {"municipality": "Lucas", "countrySubdivision": "Texas"}}]}
                if "searchAlongRoute" in url:
                    return {"results": []}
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

            B.main(["--pending"], fetch=fetch)  # nothing changed -> no requests
            self.assertEqual(n["route"], first)

            out["loops"][0]["via"].append([-97.0, 34.45])  # edit a loop -> only it rebuilds
            B.LOOPS_FILE.write_text(json.dumps(out))
            B.main(["--pending"], fetch=fetch)
            self.assertEqual(n["route"], first + 2)  # as-is + no-repeat


if __name__ == "__main__":
    unittest.main()
