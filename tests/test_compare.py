"""Tests for the planned-versus-routed check and the route shape check."""

import math
import os
import random
import time
import unittest

from unittest import mock

from route_planner import compare
from route_planner.compare import SEARCH_CAP_M, SegmentIndex, compare_routes, off_track, route_shape, sample_line
from route_planner.geo import RouteError, point_segment_m
from route_planner.gpx import Route, TrackPoint, load_route

from route_fixtures import EXAMPLES, circle_xy, route_from_xy, straight_xy


def bent_copy(xy, start_m, end_m, offset_m, step_m):
    """Copy of a straight east-west line with a rectangular detour north."""
    out = []
    for x, y in xy:
        if start_m <= x <= end_m:
            out.append((x, y + offset_m))
        else:
            out.append((x, y))
    # add the side legs of the detour so the line stays continuous
    i0 = int(round(start_m / step_m))
    i1 = int(round(end_m / step_m))
    legs_up = [(start_m, k) for k in range(0, int(offset_m), int(step_m))]
    legs_down = [(end_m, offset_m - k) for k in range(0, int(offset_m) + 1, int(step_m))]
    return out[:i0] + legs_up + out[i0 : i1 + 1] + legs_down + out[i1 + 1 :]


class SegmentIndexTest(unittest.TestCase):
    def test_matches_brute_force(self):
        rng = random.Random(1)
        line = [(rng.uniform(-3000, 3000), rng.uniform(-3000, 3000)) for _ in range(60)]
        index = SegmentIndex(line, 100.0)
        for _ in range(300):
            x, y = rng.uniform(-3500, 3500), rng.uniform(-3500, 3500)
            want = min(point_segment_m(x, y, *line[i], *line[i + 1]) for i in range(len(line) - 1))
            got = index.nearest(x, y)
            if want <= 2000:
                self.assertAlmostEqual(got, want, places=6)
            else:
                self.assertTrue(math.isinf(got) or got == want)

    def test_long_segments_matches_brute_force(self):
        # Few, long segments: each one crosses many cells.
        rng = random.Random(2)
        line = [(rng.uniform(-20000, 20000), rng.uniform(-20000, 20000)) for _ in range(8)]
        index = SegmentIndex(line, 100.0)
        for _ in range(300):
            i = rng.randrange(len(line) - 1)
            t = rng.random()
            (x1, y1), (x2, y2) = line[i], line[i + 1]
            x = x1 + t * (x2 - x1) + rng.uniform(-300, 300)
            y = y1 + t * (y2 - y1) + rng.uniform(-300, 300)
            want = min(point_segment_m(x, y, *line[k], *line[k + 1]) for k in range(len(line) - 1))
            self.assertAlmostEqual(index.nearest(x, y), want, places=6)

    def test_one_huge_segment_stays_small_and_fast(self):
        # A 1,000 km diagonal jump, as a GPS glitch would make. Its bounding box
        # holds about 50 million 100 m cells; the line itself crosses about 21,000.
        started = time.perf_counter()
        index = SegmentIndex([(-100.0, 0.0), (0.0, 0.0), (707000.0, 707000.0)], 100.0)
        entries = sum(len(v) for v in index.buckets.values())
        self.assertLess(entries, 50000)
        self.assertAlmostEqual(index.nearest(353500.0, 353600.0), 100 / math.sqrt(2), places=6)
        self.assertLess(time.perf_counter() - started, 5.0)

    def test_far_away_is_infinite(self):
        index = SegmentIndex([(0, 0), (100, 0)], 100.0)
        self.assertTrue(math.isinf(index.nearest(0, 50000)))

    def test_lower_bound_beyond_the_cap_is_never_more_than_the_true_distance(self):
        rng = random.Random(3)
        line = [(rng.uniform(-5000, 5000), rng.uniform(-5000, 5000)) for _ in range(30)]
        for cell in (100.0, 300.0):
            index = SegmentIndex(line, cell)
            for _ in range(200):
                x, y = rng.uniform(-12000, 12000), rng.uniform(-12000, 12000)
                true = min(point_segment_m(x, y, *line[i], *line[i + 1]) for i in range(len(line) - 1))
                d, bound = index.nearest_with_bound(x, y)
                self.assertLessEqual(bound, true + 1e-9)
                self.assertEqual(d, index.nearest(x, y))  # the bound never changes the distance
                if math.isinf(d):
                    self.assertGreaterEqual(true + 1e-9, index.reach())
                    self.assertGreaterEqual(bound + 1e-9, index.reach())
                else:
                    self.assertAlmostEqual(d, true, places=6)

    def test_skipping_far_samples_gives_the_same_answer_as_searching_every_one(self):
        # The routed line leaves the plan twice, going up to 20 km away and back,
        # so some samples are on it, some in between and some far beyond the cap.
        plan = straight_xy(40000, 50, heading_deg=90)
        routed = [(x, 20000.0 * math.sin(2 * math.pi * x / 40000.0) ** 2) for x, _ in plan]
        samples = sample_line(plan, 20.0)
        for threshold in (50.0, 500.0, 3000.0):  # compare_routes uses cells of max(100 m, threshold)
            with self.subTest(threshold=threshold):
                index = SegmentIndex(routed, max(100.0, threshold))
                stretches, share, worst = off_track(samples, index, threshold, 100.0, 20.0)
                searched = [index.nearest(x, y) for x, y, _ in samples]
                self.assertTrue(math.isinf(worst))
                self.assertEqual(worst, max(searched))
                self.assertEqual(share, sum(d <= threshold for d in searched) / len(searched))
                runs, start = [], None
                for i, d in enumerate(searched + [0.0]):
                    if d > threshold and start is None:
                        start = i
                    elif d <= threshold and start is not None:
                        runs.append((start, i - 1))
                        start = None
                want = [(max(0.0, samples[a][2] - 10.0), min(samples[-1][2], samples[b][2] + 10.0)) for a, b in runs]
                want = [w for w in want if w[1] - w[0] >= 100.0]
                self.assertEqual([(s.start_m, s.end_m) for s in stretches], want)
                self.assertGreater(len(want), 0)

    def test_sample_line_spacing(self):
        s = sample_line([(0, 0), (35, 0)], 10.0)
        self.assertEqual([round(p[2], 6) for p in s], [0.0, 10.0, 20.0, 30.0, 35.0])

    def test_a_route_near_a_pole_is_refused_quickly(self):
        # A few meters of great-circle distance per hop, but each hop crosses
        # the whole projected map: 45 KB of GPX once took 30 s and 1.9 GB.
        pts = [(89.0, 0.0), (89.4, 0.0), (89.8, 0.0)]
        pts += [(89.99999, lon) for _ in range(320) for lon in (0.0, 90.0, 180.0, -90.0)]
        route = Route("polar", [TrackPoint(lat, lon) for lat, lon in pts], [None] * (len(pts) - 1), "polar")
        started = time.perf_counter()
        for check in (lambda: route_shape(route), lambda: compare_routes(route, route)):
            with self.assertRaisesRegex(RouteError, "close to a pole"):
                check()
        self.assertLess(time.perf_counter() - started, 2.0)


class CompareTest(unittest.TestCase):
    def test_identical_and_reversed_routes_match(self):
        xy = straight_xy(5000, 25, heading_deg=90)
        a = route_from_xy(xy)
        for b in (route_from_xy(xy), route_from_xy(list(reversed(xy)))):
            c = compare_routes(a, b)
            self.assertTrue(c.ok)
            self.assertEqual(c.skipped, [])
            self.assertEqual(c.planned_within_share, 1.0)

    def test_finds_a_skipped_section(self):
        step = 25.0
        xy = straight_xy(6000, step, heading_deg=90)
        routed = bent_copy(xy, 2000, 3000, 400, step)
        c = compare_routes(route_from_xy(xy), route_from_xy(routed))
        self.assertFalse(c.ok)
        self.assertEqual(len(c.skipped), 1)
        s = c.skipped[0]
        # The plan is off the routed line from 2050 to 2950 m (50 m threshold).
        self.assertAlmostEqual(s.start_m, 2050, delta=15)
        self.assertAlmostEqual(s.end_m, 2950, delta=15)
        self.assertAlmostEqual(s.max_away_m, 400, delta=1)
        self.assertEqual(len(c.added), 1)
        self.assertAlmostEqual(c.length_diff_m, 800, delta=2)

    def test_small_wobble_and_short_stretches_are_ignored(self):
        xy = straight_xy(4000, 25, heading_deg=90)
        wobble = [(x, y + 20 * math.sin(x / 150)) for x, y in xy]
        self.assertTrue(compare_routes(route_from_xy(xy), route_from_xy(wobble)).ok)
        bump = bent_copy(xy, 1000, 1050, 120, 25)  # 50 m long detour
        c = compare_routes(route_from_xy(xy), route_from_xy(bump), min_stretch_m=100)
        self.assertEqual(c.skipped, [])

    def test_length_tolerance(self):
        xy = straight_xy(4000, 25, heading_deg=90)
        longer = xy + [(4000 + 25 * k, 0) for k in range(1, 17)]  # 400 m extra, on the same line
        c = compare_routes(route_from_xy(xy), route_from_xy(longer), length_tolerance=0.05)
        self.assertAlmostEqual(c.length_diff_share, 0.10, delta=0.001)
        self.assertFalse(c.ok)

    def test_bad_settings(self):
        r = route_from_xy(straight_xy(100, 10))
        with self.assertRaises(RouteError):
            compare_routes(r, r, threshold_m=0)

    def test_a_glitch_far_away_is_refused_quickly(self):
        # The plan, and the same plan with one point moved 1,000 km away.
        plan = route_from_xy(straight_xy(5000, 25, heading_deg=90))
        pts = [TrackPoint(p.lat, p.lon, p.ele) for p in plan.points]
        pts[100] = TrackPoint(pts[100].lat + 9.0, pts[100].lon, None)
        glitched = Route("glitched", pts, [None] * (len(pts) - 1), "glitched.gpx")
        started = time.perf_counter()
        with self.assertRaises(RouteError) as cm:
            compare_routes(plan, glitched)
        self.assertLess(time.perf_counter() - started, 5.0)
        self.assertIn("glitched.gpx: point 101", str(cm.exception))

    def test_routes_far_apart_for_a_long_way_are_compared_quickly(self):
        # Two 200 km routes 3 km apart: every sample is beyond the search cap.
        a = route_from_xy(straight_xy(200000, 200, heading_deg=90))
        b = route_from_xy(straight_xy(200000, 200, heading_deg=90, start=(0.0, 3000.0)))
        started = time.perf_counter()
        c = compare_routes(a, b)
        self.assertLess(time.perf_counter() - started, 5.0)
        self.assertEqual(len(c.skipped), 1)
        self.assertTrue(math.isinf(c.skipped[0].max_away_m))
        self.assertEqual(c.planned_within_share, 0.0)

    def test_a_threshold_above_the_search_cap_still_measures_the_distance(self):
        # 2.5 km apart is beyond the 2 km cap, but the index's cells grow with
        # the threshold, so the distance is still found and is within 3 km.
        a = route_from_xy(straight_xy(20000, 100, heading_deg=90))
        b = route_from_xy(straight_xy(20000, 100, heading_deg=90, start=(0.0, 2500.0)))
        c = compare_routes(a, b, threshold_m=3000.0)
        self.assertTrue(c.ok)
        self.assertEqual(c.planned_within_share, 1.0)
        self.assertAlmostEqual(c.max_away_m, 2500.0, delta=1.0)

    def test_example_detour_is_found_and_covers_the_rough_section(self):
        plan = load_route(os.path.join(EXAMPLES, "example-loop.gpx"))
        routed = load_route(os.path.join(EXAMPLES, "example-loop-routed.geojson"))
        c = compare_routes(plan, routed)
        self.assertEqual(len(c.skipped), 1)
        s = c.skipped[0]
        total = c.planned_m
        self.assertLess(s.start_m / total, 0.38)
        self.assertGreater(s.end_m / total, 0.41)
        self.assertAlmostEqual(c.planned_within_share, 0.93, delta=0.01)


class ShapeTest(unittest.TestCase):
    def test_loop(self):
        self.assertEqual(route_shape(route_from_xy(circle_xy(2000, 400))).kind, "loop")

    def test_out_and_back(self):
        out = straight_xy(5000, 25, heading_deg=45)
        shape = route_shape(route_from_xy(out + out[-2::-1]))
        self.assertEqual(shape.kind, "out-and-back")
        self.assertGreater(shape.retraced_share, 0.9)
        self.assertAlmostEqual(shape.start_end_gap_m, 0.0, places=6)

    def test_lollipop(self):
        stem = straight_xy(3000, 25, heading_deg=0)
        loop = [(x, y + 3000 + 1500) for x, y in circle_xy(1500, 300)]
        xy = stem + loop[1:] + stem[::-1][1:]
        shape = route_shape(route_from_xy(xy))
        self.assertEqual(shape.kind, "lollipop")
        self.assertGreater(shape.retraced_share, 0.3)
        self.assertLess(shape.retraced_share, 0.75)

    def test_point_to_point(self):
        shape = route_shape(route_from_xy(straight_xy(8000, 25)))
        self.assertEqual(shape.kind, "point-to-point")
        self.assertAlmostEqual(shape.start_end_gap_m, 8000, delta=5)

    def test_a_short_straight_track_is_not_a_loop(self):
        # Start and end are 111 m apart, inside the 200 m gap, but that is the
        # whole length of the route.
        shape = route_shape(route_from_xy([(0.0, 0.0), (0.0, 111.0)]))
        self.assertEqual(shape.kind, "point-to-point")
        self.assertEqual(route_shape(route_from_xy(straight_xy(150, 10))).kind, "point-to-point")

    def test_a_small_closed_loop_is_still_a_loop(self):
        shape = route_shape(route_from_xy(circle_xy(100, 60)))  # about 630 m round
        self.assertEqual(shape.kind, "loop")
        self.assertLess(shape.start_end_gap_m, 1.0)

    def test_many_laps_of_a_tiny_square_are_classified_quickly(self):
        # Every sample lands in the same few cells; checking each against all
        # the others took four times as long for every doubling of the laps.
        side = (25.0 - 1e-4) / 4
        square = [(0.0, 0.0), (side, 0.0), (side, side), (0.0, side)]
        xy = square * int(200_000 / (4 * side)) + [(0.0, 0.0)]
        started = time.perf_counter()
        shape = route_shape(route_from_xy(xy))
        self.assertLess(time.perf_counter() - started, 5.0)  # 19 s without the cap per cell
        self.assertIn(shape.kind, ("loop", "lollipop", "out-and-back", "point-to-point"))

    def test_the_shape_check_does_bounded_work_however_many_laps(self):
        # 1,200 km of laps of small circles, the most a find answer may hold:
        # every sample has hundreds of others nearby.
        xy, total, r = [], 0.0, 20.0
        while total < 1_190_000:
            n = max(6, int(2 * math.pi * r / 10))
            xy += [(r * math.sin(-2 * math.pi * i / n), r * math.cos(-2 * math.pi * i / n) - r) for i in range(n)]
            total += 2 * math.pi * r
            r = 20.0 + (r - 13.0) % 90.0
        xy.append(xy[0])
        reads = [0]

        class Counted(list):
            def __getitem__(self, i):
                reads[0] += 1
                return list.__getitem__(self, i)

        real = compare.sample_line
        with mock.patch.object(compare, "sample_line", lambda *a: Counted(real(*a))):
            shape = route_shape(route_from_xy(xy))
        n = int(total / compare.SHAPE_SAMPLE_M) + 1
        near = 2 * compare.RETRACE_MIN_SEPARATION_M / compare.SHAPE_SAMPLE_M + 1  # skipped, too close along the route
        bound = 2 * n + compare.MAX_SHAPE_CHECKS * (1 + near + compare.RETRACE_SAMPLE_CAP + 1)
        self.assertLess(reads[0], bound)
        self.assertEqual(shape.kind, "loop")

    def test_a_long_out_and_back_is_still_one_when_only_some_samples_are_checked(self):
        xy = straight_xy(30_000, 50)
        with mock.patch.object(compare, "MAX_SHAPE_CHECKS", 100):
            shape = route_shape(route_from_xy(xy + xy[-2::-1]))
        self.assertEqual(shape.kind, "out-and-back")
        self.assertGreater(shape.retraced_share, 0.9)

    def test_two_loops_through_one_point_are_not_retracing(self):
        # Both loops pass the shared point heading the same way.
        a = circle_xy(1000, 200, center=(0, 1000))
        b = [(x, -y) for x, y in a]
        shape = route_shape(route_from_xy(a + b[1:]))
        self.assertEqual(shape.kind, "loop")
        self.assertLess(shape.retraced_share, 0.02)


if __name__ == "__main__":
    unittest.main()
