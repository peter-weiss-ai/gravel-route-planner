"""Tests for distance and projection helpers."""

import math
import unittest

from route_planner.geo import EARTH_RADIUS_M, LocalProjection, cumulative_m, haversine_m, point_segment_m


class HaversineTest(unittest.TestCase):
    def test_one_degree_of_latitude(self):
        expected = 2 * math.pi * EARTH_RADIUS_M / 360
        self.assertAlmostEqual(haversine_m(0.0, 0.3, 1.0, 0.3), expected, places=3)

    def test_zero_distance(self):
        self.assertEqual(haversine_m(0.2, 0.3, 0.2, 0.3), 0.0)

    def test_across_the_antimeridian(self):
        d = haversine_m(0.0, 179.9, 0.0, -179.9)
        self.assertAlmostEqual(d, 0.2 * 2 * math.pi * EARTH_RADIUS_M / 360, places=3)

    def test_cumulative(self):
        pts = [(0.2, 0.3), (0.21, 0.3), (0.22, 0.3)]
        cum = cumulative_m(pts)
        self.assertEqual(cum[0], 0.0)
        self.assertAlmostEqual(cum[2], 2 * cum[1], places=6)


class ProjectionTest(unittest.TestCase):
    def test_round_trip(self):
        p = LocalProjection(0.2, 0.3)
        for x, y in [(0, 0), (1234.5, -987.6), (-15000, 22000)]:
            lat, lon = p.to_latlon(x, y)
            x2, y2 = p.to_xy(lat, lon)
            self.assertAlmostEqual(x, x2, places=6)
            self.assertAlmostEqual(y, y2, places=6)

    def test_matches_great_circle_over_a_ride(self):
        p = LocalProjection(0.2, 0.3)
        a = p.to_latlon(-6000, -4000)
        b = p.to_latlon(7000, 5000)
        flat = math.hypot(13000, 9000)
        self.assertLess(abs(haversine_m(*a, *b) - flat) / flat, 0.001)

    def test_around_handles_the_antimeridian(self):
        p = LocalProjection.around([(0.0, 179.95), (0.0, -179.95)])
        x1, _ = p.to_xy(0.0, 179.95)
        x2, _ = p.to_xy(0.0, -179.95)
        self.assertLess(abs(x2 - x1), 12000)  # about 11 km, not most of the way round the Earth


class PointSegmentTest(unittest.TestCase):
    def test_perpendicular(self):
        self.assertAlmostEqual(point_segment_m(5, 3, 0, 0, 10, 0), 3.0)

    def test_beyond_the_ends(self):
        self.assertAlmostEqual(point_segment_m(-3, 4, 0, 0, 10, 0), 5.0)
        self.assertAlmostEqual(point_segment_m(13, 4, 0, 0, 10, 0), 5.0)

    def test_zero_length_segment(self):
        self.assertAlmostEqual(point_segment_m(3, 4, 0, 0, 0, 0), 5.0)


if __name__ == "__main__":
    unittest.main()
