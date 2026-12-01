"""Tests for the BRouter link builder (text only; no network)."""

import os
import unittest

from route_planner.geo import M_PER_MILE, RouteError
from route_planner.gpx import load_route
from route_planner.links import (
    MAX_WAYPOINTS,
    brouter_api_url,
    brouter_web_url,
    parse_point,
    sample_waypoints,
    zoom_for,
)

from route_fixtures import EXAMPLES, route_from_xy, straight_xy

PTS = [(0.2, 0.3), (0.21, 0.31)]


class UrlTest(unittest.TestCase):
    def test_web_url(self):
        url = brouter_web_url(PTS)
        self.assertEqual(
            url,
            "https://brouter.de/brouter-web/#map=16/0.20500/0.30500/standard"
            "&lonlats=0.300000,0.200000;0.310000,0.210000&profile=trekking",
        )

    def test_api_url(self):
        url = brouter_api_url(PTS, profile="fastbike", base="https://brouter.example.com/brouter")
        self.assertEqual(
            url,
            "https://brouter.example.com/brouter?lonlats=0.300000,0.200000|0.310000,0.210000"
            "&profile=fastbike&alternativeidx=0&format=geojson",
        )

    def test_negative_zero_and_rounding(self):
        url = brouter_web_url([(-0.0000001, 0.3), (0.2, -0.0000004)])
        self.assertIn("0.300000,0.000000;0.000000,0.200000", url)

    def test_rejects_unsafe_or_bad_values(self):
        with self.assertRaises(RouteError):
            brouter_web_url(PTS, profile="trek&nogos=1")
        with self.assertRaises(RouteError):
            brouter_web_url(PTS, layer="a b")
        with self.assertRaises(RouteError):
            brouter_web_url(PTS, base="javascript:alert(1)")
        for bad in ({"profile": "trekking\n"}, {"base": "https://brouter.de/brouter-web/\n"}):
            with self.subTest(bad=bad), self.assertRaises(RouteError):
                brouter_web_url(PTS, **bad)  # $ in a regular expression also matches before a final newline
        with self.assertRaises(RouteError):
            brouter_api_url(PTS, base="https://brouter.de/brouter\n")
        with self.assertRaises(RouteError):
            brouter_api_url(PTS, fmt="exe")
        with self.assertRaises(RouteError):
            brouter_web_url(PTS[:1])
        with self.assertRaises(RouteError):
            brouter_web_url([(0.2, 0.3)] * (MAX_WAYPOINTS + 1))
        with self.assertRaises(RouteError):
            brouter_web_url([(0.2, 0.3), (91.0, 0.3)])

    def test_zoom(self):
        self.assertEqual(zoom_for([(0.2, 0.3), (0.2, 0.3)]), 15)
        self.assertEqual(zoom_for([(-60, -170), (60, 170)]), 3)
        self.assertGreater(zoom_for([(0.2, 0.3), (0.201, 0.301)]), zoom_for(PTS))

    def test_parse_point(self):
        self.assertEqual(parse_point("0.2,0.3"), (0.2, 0.3))
        for bad in ("0.2", "a,b", "0.2,0.3,0.4", "100,0"):
            with self.assertRaises(RouteError):
                parse_point(bad)


class SampleTest(unittest.TestCase):
    def test_spacing_includes_start_and_end(self):
        r = route_from_xy(straight_xy(10000, 20))
        pts = sample_waypoints(r, every_m=2500)
        self.assertEqual(len(pts), 5)
        self.assertEqual(pts[0], r.latlons()[0])
        self.assertEqual(pts[-1], r.latlons()[-1])

    def test_short_tail_is_merged_into_the_end(self):
        r = route_from_xy(straight_xy(10200, 20))
        self.assertEqual(len(sample_waypoints(r, every_m=2500)), 5)
        self.assertEqual(len(sample_waypoints(r, every_m=50000)), 2)

    def test_count(self):
        r = route_from_xy(straight_xy(10000, 20))
        self.assertEqual(len(sample_waypoints(r, count=7)), 7)
        with self.assertRaises(RouteError):
            sample_waypoints(r, count=1)
        with self.assertRaises(RouteError):
            sample_waypoints(r, every_m=0)

    def test_out_and_back_keeps_its_turnaround(self):
        r = load_route(os.path.join(EXAMPLES, "example-out-and-back.gpx"))
        latlons = r.latlons()
        turnaround = latlons[len(latlons) // 2]  # the synthetic route turns at its middle point
        plain = sample_waypoints(r, every_m=3 * M_PER_MILE, include_farthest=False)
        pts = sample_waypoints(r, every_m=3 * M_PER_MILE)
        self.assertEqual(len(plain), 5)
        self.assertNotIn(turnaround, plain)
        self.assertEqual(len(pts), 6)
        self.assertEqual(pts[3], turnaround)
        self.assertEqual(pts[0], pts[-1])  # out and back to the same point

    def test_farthest_point_not_added_when_a_waypoint_is_near(self):
        # A 5 km out-and-back: the turnaround is 5,000 m along and farthest from the start.
        out = straight_xy(5000, 20)
        r = route_from_xy(out + out[-2::-1])
        turnaround = r.latlons()[len(out) - 1]
        # Every 2,450 m puts a waypoint 4,900 m along, 100 m short of the turnaround.
        near = sample_waypoints(r, every_m=2450)
        self.assertEqual(near, sample_waypoints(r, every_m=2450, include_farthest=False))
        self.assertNotIn(turnaround, near)
        # Every 3,000 m leaves the nearest waypoint 1,000 m away, so the turnaround is added.
        far = sample_waypoints(r, every_m=3000)
        self.assertEqual(len(far), len(sample_waypoints(r, every_m=3000, include_farthest=False)) + 1)
        self.assertIn(turnaround, far)


if __name__ == "__main__":
    unittest.main()
