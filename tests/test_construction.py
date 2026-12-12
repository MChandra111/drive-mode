"""Construction along a route (scripts/construction.py) on synthetic roads. Run: python -m unittest discover tests"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import construction as C  # noqa: E402

KM = 1 / 111.195  # degrees of latitude
ROUTE = {"coords": [[-97.0, 33.0], [-97.0, 33.0 + 5 * KM]], "instructions": [{"d": 0, "street": "Farm Rd"}]}


def line(x, a, z):
    return [[x, 33.0 + a * KM], [x, 33.0 + z * KM]]


class WorksAlong(unittest.TestCase):
    def test_either_direction_counts_once(self):
        got = C.works_along(ROUTE, [(line(-97.0, 1, 2), "FM-1"), (line(-97.0, 2, 1), "FM-1")])
        self.assertEqual([g["road"] for g in got], ["FM 1"])
        self.assertAlmostEqual(got[0]["fromM"], 1000, delta=60)
        self.assertAlmostEqual(got[0]["toM"], 2000, delta=60)

    def test_crossing_and_parallel_roads_dont_count(self):
        cross = [[-97.01, 33.0 + 2 * KM], [-96.99, 33.0 + 2 * KM]]
        self.assertEqual(C.works_along(ROUTE, [(cross, "FM-2"), (line(-97.001, 1, 2), "FM-3")]), [])

    def test_far_apart_works_stay_apart_and_take_the_street_name(self):
        got = C.works_along(ROUTE, [(line(-97.0, 4, 4.5), None), (line(-97.0, 0.5, 1), None)])
        self.assertEqual([g["road"] for g in got], ["Farm Rd", "Farm Rd"])
        self.assertLess(got[0]["toM"], got[1]["fromM"])


class Requests(unittest.TestCase):
    def test_long_routes_are_split_under_the_limit(self):
        long = [[-97 + i * 0.02, 33 + i * 0.02] for i in range(100)]
        bs = C.boxes(long)
        self.assertGreater(len(bs), 1)
        for w, s, e, n in bs:
            self.assertLessEqual(C.haversine((w, s), (e, s)) * C.haversine((w, s), (w, n)) / 1e6, C.MAX_BOX_KM2)

    def test_one_failure_is_left_out_and_other_kinds_ignored(self):
        def fetch(url):
            if "-90" in url:
                raise RuntimeError("HTTP 500")
            prop = lambda c: {"properties": {"iconCategory": c, "roadNumbers": ["FM-1"]},
                              "geometry": {"type": "LineString", "coordinates": line(-97.0, 1, 2)}}
            return {"incidents": [prop(9), prop(6)]}
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ok.json").write_text(json.dumps(ROUTE))
            Path(d, "bad.json").write_text(json.dumps({"coords": [[-90.0, 33.0], [-90.0, 33.1]]}))
            got = C.check_all("k", d, fetch, log=lambda *_: None)
        self.assertEqual(list(got), ["ok"])
        self.assertEqual(len(got["ok"]), 1)


class Remember(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 12, 10, tzinfo=dt.timezone.utc)

    def last(self, days, works, built="b1"):
        t = (self.NOW - dt.timedelta(days=days)).isoformat()
        return {"checkedAt": t, "built": {"a": built}, "routes": {"a": [{**w, "seenAt": t} for w in works]}}

    def run_it(self, now_works, last):
        return C.remember({"a": now_works}, last, {"a": "b1"}, self.NOW)

    def test_kept_for_days_then_dropped(self):
        w = {"fromM": 1000, "toM": 2000, "road": "FM 1"}
        doc = self.run_it([], self.last(2, [w]))
        self.assertEqual(doc["routes"]["a"][0]["seenAt"][:10], "2026-12-10")
        # still the day it was really seen after another empty check, so it runs out
        again = C.remember({"a": []}, doc, {"a": "b1"}, self.NOW + dt.timedelta(days=2))
        self.assertEqual(again["routes"]["a"], [])

    def test_seen_again_replaces_the_old_one(self):
        w = {"fromM": 1000, "toM": 2000, "road": "FM 1"}
        other = {"fromM": 9000, "toM": 9500, "road": "FM 1"}
        got = self.run_it([{**w, "fromM": 950}], self.last(1, [w, other]))["routes"]["a"]
        self.assertEqual([(g["fromM"], g["seenAt"][:10]) for g in got], [(950, "2026-12-12"), (9000, "2026-12-11")])

    def test_rebuilt_or_removed_routes_are_forgotten(self):
        w = {"fromM": 1000, "toM": 2000, "road": "FM 1"}
        self.assertEqual(self.run_it([], self.last(1, [w], built="b0"))["routes"]["a"], [])
        self.assertEqual(C.remember({}, self.last(1, [w]), {}, self.NOW)["routes"], {})

    def test_failed_check_keeps_the_old_date(self):
        last = self.last(1, [{"fromM": 1000, "toM": 2000, "road": "FM 1"}])
        doc = C.remember({}, last, {"a": "b1"}, self.NOW)
        self.assertEqual(doc["checkedAt"], last["checkedAt"])
        self.assertEqual(len(doc["routes"]["a"]), 1)
        self.assertIsNone(C.remember({}, None, {"a": "b1"}, self.NOW)["checkedAt"])

    def test_first_format_without_dates_is_read(self):
        last = {"checkedAt": "2026-12-12T05:28:52+00:00", "routes": {"a": [{"fromM": 1000, "toM": 2000, "road": "FM 1"}]}}
        self.assertEqual(self.run_it([], last)["routes"]["a"][0]["seenAt"], "2026-12-12T05:28:52+00:00")


if __name__ == "__main__":
    unittest.main()
