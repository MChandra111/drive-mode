"""Road discovery (scripts/discover_roads.py) on synthetic roads. Run: python -m unittest discover tests"""
import math
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import discover_roads as D  # noqa: E402

START = (-97.12, 33.50)
DLNG = 1 / (111320 * math.cos(math.radians(START[1])))
DLAT = 1 / 110574


def xy(x, y):
    """Metres east/north of START -> [lng, lat]."""
    return [START[0] + x * DLNG, START[1] + y * DLAT]


def way(wid, nodes, pts, **tags):
    return {"type": "way", "id": wid, "nodes": nodes,
            "geometry": [{"lon": p[0], "lat": p[1]} for p in pts], "tags": {"highway": "tertiary", **tags}}


def straight(length_m, step=50):
    return [xy(x, 0) for x in range(0, length_m + 1, step)]


def wiggly(length_m, amp=60, wavelength=400, step=10):
    """A road that keeps bending left and right (a sine wave)."""
    return [xy(x, amp * math.sin(2 * math.pi * x / wavelength)) for x in range(0, length_m + 1, step)]


def png(width, height, pixels, ctype=2, filt=0):
    """Encode RGB rows (lists of (r, g, b)) as a PNG, with every row using filter type `filt`."""
    bpp = 3 if ctype == 2 else 4
    raw, prev = b"", bytes(width * bpp)
    for row in pixels:
        line = bytes(v for p in row for v in (p if ctype == 2 else (*p, 255)))
        if filt == 1:  # Sub
            enc = bytes((line[i] - (line[i - bpp] if i >= bpp else 0)) & 255 for i in range(len(line)))
        elif filt == 2:  # Up
            enc = bytes((line[i] - prev[i]) & 255 for i in range(len(line)))
        else:
            enc = line
        raw += bytes([filt]) + enc
        prev = line

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, ctype, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class Splitting(unittest.TestCase):
    def test_t_junction_makes_three_sections(self):
        # A main road east-west with a side road meeting it in the middle (node 3).
        main = way(1, [1, 2, 3, 4, 5], [xy(0, 0), xy(500, 0), xy(1000, 0), xy(1500, 0), xy(2000, 0)])
        side = way(2, [3, 6, 7], [xy(1000, 0), xy(1000, 500), xy(1000, 1000)], name="Side Rd")
        secs = D.split_sections([main, side])
        self.assertEqual(sorted(len(s["nodes"]) for s in secs), [3, 3, 3])
        for s in secs:
            self.assertAlmostEqual(D.line_length(s["coords"]), 1000, delta=10)
        self.assertIn(["Side Rd"], [s["names"] for s in secs])

    def test_way_split_for_a_tag_change_is_joined_back(self):
        a = way(1, [1, 2, 3], [xy(0, 0), xy(500, 0), xy(1000, 0)], name="FM 1", maxspeed="55 mph")
        b = way(2, [3, 4, 5], [xy(1000, 0), xy(1500, 0), xy(2000, 0)], name="FM 1", maxspeed="45 mph")
        secs = D.split_sections([a, b])
        self.assertEqual(len(secs), 1)
        self.assertEqual(secs[0]["nodes"], [1, 2, 3, 4, 5])
        self.assertEqual(secs[0]["names"], ["FM 1"])
        self.assertEqual(secs[0]["ways"], [1, 2])

    def test_unpaved_private_and_residential_are_dropped(self):
        ok = way(1, [1, 2], [xy(0, 0), xy(1000, 0)])
        dirt = way(2, [2, 3], [xy(1000, 0), xy(2000, 0)], surface="gravel")
        private = way(3, [2, 4], [xy(1000, 0), xy(1000, 1000)], access="private")
        street = way(4, [2, 5], [xy(1000, 0), xy(1000, -1000)], highway="residential")
        frontage = way(5, [1, 6], [xy(0, 0), xy(-1000, 0)], name="Interstate 35 Frontage Road")
        secs = D.split_sections([ok, dirt, private, street, frontage])
        self.assertEqual([s["ways"] for s in secs], [[1]])

    def test_a_ring_with_no_junction_is_one_section(self):
        ring = way(1, [1, 2, 3, 4, 1], [xy(0, 0), xy(1000, 0), xy(1000, 1000), xy(0, 1000), xy(0, 0)])
        secs = D.split_sections([ring])
        self.assertEqual(len(secs), 1)
        self.assertAlmostEqual(D.line_length(secs[0]["coords"]), 4000, delta=20)

    def test_unnamed_roads_are_flagged(self):
        named = way(1, [1, 2], [xy(0, 0), xy(1000, 0)], name="FM 1")
        bare = way(2, [3, 4], [xy(0, 500), xy(1000, 500)])
        flags = {tuple(s["ways"]): s["named"] for s in D.split_sections([named, bare])}
        self.assertEqual(flags, {(1,): True, (2,): False})

    def test_side_streets_per_mile(self):
        nodes = list(range(1, 22))
        sec = D.split_sections([way(1, nodes, [xy(i * 100, 0) for i in range(21)], name="Collector")])[0]
        s = D.score_section(sec, side_nodes=set(range(2, 21, 2)))  # 10 streets in 2 km
        self.assertAlmostEqual(s["sideStreetsPerMi"], 10 / (2000 / 1609.344), delta=0.2)

    def test_duplicate_ways_from_overlapping_tiles_count_once(self):
        a = way(1, [1, 2, 3], [xy(0, 0), xy(500, 0), xy(1000, 0)])
        self.assertEqual(len(D.split_sections([a, dict(a)])), 1)


class Scoring(unittest.TestCase):
    def test_straight_road_has_no_curves(self):
        s = D.score_section({"coords": straight(3000)})
        self.assertEqual(s["degPerMi"], 0)
        self.assertEqual(s["curves"], 1)
        self.assertEqual(s["longestRunMi"], 0)

    def test_wiggly_road_is_curvy_with_a_long_run(self):
        s = D.score_section({"coords": wiggly(4000)})
        self.assertGreater(s["degPerMi"], D.TWISTY_STEPS[-1])
        self.assertEqual(s["curves"], 5)
        self.assertGreater(s["longestRunMi"], 2.0)

    def test_two_curvy_runs_separated_by_a_straight(self):
        pts = wiggly(1600) + [xy(x, 0) for x in range(1650, 3601, 50)]  # bends, then 2 km straight
        pts += [[q[0] + 3600 * DLNG, q[1]] for q in wiggly(1600)[1:]]  # then bends again
        runs = D.curvy_runs(pts)
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(z - a > 1000 for a, z, _ in runs))

    def test_wooded_share(self):
        wood = [(xy(-100, -200)[0], xy(-100, -200)[1]), tuple(xy(1000, -200)), tuple(xy(1000, 200)),
                tuple(xy(-100, 200)), (xy(-100, -200)[0], xy(-100, -200)[1])]
        idx = D.WoodsIndex([([wood], [], (wood[0][0], wood[0][1], wood[2][0], wood[2][1]))])
        self.assertAlmostEqual(D.wooded_share(straight(2000), idx), 0.5, delta=0.05)

    def test_wood_with_a_clearing(self):
        outer = [tuple(xy(*p)) for p in ((-100, -200), (2100, -200), (2100, 200), (-100, 200), (-100, -200))]
        hole = [tuple(xy(*p)) for p in ((500, -100), (1500, -100), (1500, 100), (500, 100), (500, -100))]
        idx = D.WoodsIndex([([outer], [hole], (outer[0][0], outer[0][1], outer[2][0], outer[2][1]))])
        self.assertAlmostEqual(D.wooded_share(straight(2000), idx), 0.5, delta=0.05)

    def test_relation_rings_are_joined(self):
        def g(*ps):
            return [{"lon": xy(*p)[0], "lat": xy(*p)[1]} for p in ps]
        rel = {"type": "relation", "id": 9, "members": [
            {"type": "way", "role": "outer", "geometry": g((0, 0), (1000, 0), (1000, 1000))},
            {"type": "way", "role": "outer", "geometry": g((0, 0), (0, 1000), (1000, 1000))}]}
        polys = D.woods_polygons([rel])
        self.assertEqual(len(polys), 1)
        self.assertTrue(D.WoodsIndex(polys).contains(xy(500, 500)))
        self.assertFalse(D.WoodsIndex(polys).contains(xy(1500, 500)))

    def test_climb_ignores_small_wiggles(self):
        self.assertEqual(D.climb([100, 101, 100, 102, 100, 101]), (0.0, 0.0))
        up, down = D.climb([100, 110, 120, 105, 100])
        self.assertEqual((up, down), (20.0, 20.0))

    def test_wooded_and_hilly_ranks_above_open_farmland_at_similar_curves(self):
        base = {"miles": 4.0, "degPerMi": 60.0, "longestRunMi": 1.0}
        farm = dict(base, wooded=0.0, hillsFtPerMi=20.0)
        woods = dict(base, wooded=0.8, hillsFtPerMi=20.0)
        hills = dict(base, wooded=0.0, hillsFtPerMi=120.0)
        self.assertGreater(D.rank_score(woods), D.rank_score(farm))
        self.assertGreater(D.rank_score(hills), D.rank_score(farm))
        # ...but trees don't make a straight road worth driving
        straight_woods = dict(woods, degPerMi=5.0, longestRunMi=0.0)
        self.assertLess(D.rank_score(straight_woods), D.rank_score(farm))

    def test_subdivision_collector_ranks_below_country_road(self):
        base = {"miles": 2.0, "degPerMi": 150.0, "longestRunMi": 1.5, "wooded": 0.0, "hillsFtPerMi": 40.0}
        country = dict(base, sideStreetsPerMi=1.0)
        maze = dict(base, sideStreetsPerMi=14.0)
        self.assertEqual(D.rank_score(country), D.rank_score(dict(base, sideStreetsPerMi=None)))
        self.assertLess(D.rank_score(maze), D.rank_score(country) / 4)

    def test_town_roads_rank_below_country_roads(self):
        base = {"miles": 2.0, "degPerMi": 150.0, "longestRunMi": 1.5, "wooded": 0.0, "hillsFtPerMi": 40.0}
        self.assertEqual(D.rank_score(dict(base, townJunctions=5)), D.rank_score(base))
        self.assertAlmostEqual(D.rank_score(dict(base, townJunctions=60)), D.rank_score(base) / 4, delta=0.01)

    def test_town_density_counts_junctions_nearby(self):
        # A grid of roads every 500 m (a town) next to a lone road far away.
        ways, k = [], 1000
        for i in range(5):
            ways.append(way(i + 1, [k + i * 10 + j for j in range(5)], [xy(i * 500, j * 500) for j in range(5)]))
            ways.append(way(i + 11, [k + j * 10 + i for j in range(5)], [xy(j * 500, i * 500) for j in range(5)]))
        lone = way(99, [1, 2], [xy(20000, 0), xy(22000, 0)])
        secs = D.split_sections(ways + [lone])
        grid = D.junction_grid(secs)
        self.assertGreater(D.town_density([xy(0, 1000), xy(2000, 1000)], grid), 10)
        self.assertLessEqual(D.town_density([xy(20000, 0), xy(22000, 0)], grid), 2)

    def test_hills_count_extra_for_stretches(self):
        hills = {"miles": 4.0, "degPerMi": 60.0, "longestRunMi": 1.0, "wooded": 0.0, "hillsFtPerMi": 120.0}
        self.assertGreater(D.rank_score(hills, "stretches"), D.rank_score(hills, "loops"))

    def test_short_sections_are_trusted_less(self):
        short = {"miles": 0.5, "degPerMi": 150.0, "longestRunMi": 0.3, "wooded": 0, "hillsFtPerMi": 0}
        long_ = {"miles": 5.0, "degPerMi": 65.0, "longestRunMi": 1.0, "wooded": 0, "hillsFtPerMi": 0}
        self.assertGreater(D.rank_score(long_), D.rank_score(short))


class Terrain(unittest.TestCase):
    def test_decode_png_with_filters(self):
        pixels = [[(r, c, (r * c) % 256) for c in range(5)] for r in range(4)]
        for ctype in (2, 6):
            for filt in (0, 1, 2):
                w, h, rows, bpp = D.decode_png(png(5, 4, pixels, ctype, filt))
                self.assertEqual((w, h), (5, 4))
                self.assertEqual(tuple(rows[3][4 * bpp:4 * bpp + 3]), pixels[3][4])

    def test_terrarium_elevation(self):
        # Terrarium: metres = R * 256 + G + B / 256 - 32768. Whole tile at 200 m.
        r, g = divmod(200 + 32768, 256)
        tile = png(256, 256, [[(r, g, 0)] * 256 for _ in range(256)])
        urls = []
        with tempfile.TemporaryDirectory() as d:
            t = D.Terrain(zoom=12, fetch=lambda url: urls.append(url) or tile, cache=d)
            self.assertAlmostEqual(t.elevation(*START), 200.0)
        self.assertTrue(urls and all("/12/" in u for u in urls))

    def test_tiles_snap_to_grid(self):
        ts = D.tiles((-97.3, 33.1, -96.9, 33.4))
        self.assertEqual(ts[0], (-97.5, 33.0, -97.25, 33.25))
        self.assertEqual(len(ts), 6)


if __name__ == "__main__":
    unittest.main()
