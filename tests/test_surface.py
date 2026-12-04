"""Tests for surface classes and difficulty screening."""

import os
import unittest
from unittest import mock

from route_planner import surface

from route_planner.geo import RouteError
from route_planner.gpx import load_route
from route_planner.surface import Limits, check, classify, parse_mtb_scale, screen

from route_fixtures import EXAMPLES, route_from_xy, straight_xy


class ClassifyTest(unittest.TestCase):
    def test_classes(self):
        cases = [
            ({"highway": "residential", "surface": "asphalt"}, ("paved", False)),
            ({"highway": "residential"}, ("paved", True)),
            ({"highway": "track", "surface": "gravel"}, ("gravel", False)),
            ({"highway": "track", "tracktype": "grade3"}, ("gravel", True)),
            ({"highway": "track", "tracktype": "grade1"}, ("paved", True)),
            ({"highway": "unclassified", "surface": "dirt"}, ("gravel", False)),
            ({"highway": "path", "surface": "dirt"}, ("trail", False)),
            ({"highway": "path"}, ("trail", True)),
            ({"highway": "cycleway", "surface": "asphalt"}, ("paved", False)),
            ({"highway": "cycleway"}, ("paved", True)),
            ({"highway": "footway", "surface": "gravel"}, ("trail", False)),
            ({"surface": "asphalt;gravel"}, ("paved", False)),
            ({"route": "bicycle"}, ("unknown", False)),
            (None, ("unknown", False)),
        ]
        for tags, want in cases:
            self.assertEqual(classify(tags), want, tags)

    def test_parse_mtb_scale(self):
        self.assertEqual(parse_mtb_scale("2"), 2.0)
        self.assertEqual(parse_mtb_scale("1+"), 1.5)
        self.assertEqual(parse_mtb_scale("1-"), 0.5)
        self.assertEqual(parse_mtb_scale(" 3 "), 3.0)
        self.assertIsNone(parse_mtb_scale("easy"))

    def test_parse_mtb_scale_ranges_lists_and_junk(self):
        # A range or a list is read at its hardest grade, never its easiest.
        self.assertEqual(parse_mtb_scale("1-2"), 2.0)
        self.assertEqual(parse_mtb_scale("2 - 1+"), 2.0)
        self.assertEqual(parse_mtb_scale("1;2"), 2.0)
        self.assertEqual(parse_mtb_scale("0;1+"), 1.5)
        for junk in ("2 or 3", "7", "12", "1x", "", "-1", "1;easy"):
            self.assertIsNone(parse_mtb_scale(junk), junk)


class CheckTest(unittest.TestCase):
    def test_each_rule(self):
        limits = Limits()
        flagged = {
            "mtb:scale": {"highway": "path", "mtb:scale": "2"},
            "mtb:scale:imba": {"highway": "path", "mtb:scale:imba": "2"},
            "smoothness": {"highway": "track", "smoothness": "very_bad"},
            "tracktype": {"highway": "track", "tracktype": "grade5"},
            "sac_scale": {"highway": "path", "sac_scale": "mountain_hiking"},
            "steps": {"highway": "steps"},
            "bicycle=no": {"highway": "footway", "bicycle": "no"},
            "bicycle=private": {"highway": "track", "bicycle": "private"},
            "bicycle=dismount": {"highway": "footway", "bicycle": "dismount"},
            "access=private": {"highway": "track", "access": "private"},
            "access=no": {"highway": "path", "access": "no"},
            "mtb:scale=1-2": {"highway": "path", "mtb:scale": "1-2"},
            "surface=sand": {"highway": "track", "surface": "sand"},
        }
        for word, tags in flagged.items():
            reasons = check(tags, limits)
            self.assertEqual(len(reasons), 1, tags)
            self.assertIn(word, reasons[0])
        fine = [
            {"highway": "path", "mtb:scale": "1"},
            {"highway": "path", "mtb:scale": "1-"},
            {"highway": "track", "smoothness": "bad", "tracktype": "grade4"},
            {"highway": "path", "sac_scale": "hiking"},
            {"highway": "track", "smoothness": "unknown_value"},
            # A bicycle tag that allows bikes overrides a closed access tag.
            {"highway": "track", "access": "private", "bicycle": "yes"},
            {"highway": "path", "access": "no", "bicycle": "designated"},
            {"highway": "track", "access": "destination"},
        ]
        for tags in fine:
            self.assertEqual(check(tags, limits), [], tags)
        self.assertEqual(check(None, limits), [])

    def test_limits_change_the_result(self):
        tags = {"highway": "path", "mtb:scale": "1+"}
        self.assertTrue(check(tags, Limits()))
        self.assertFalse(check(tags, Limits(max_mtb_scale=2)))
        self.assertFalse(check({"highway": "steps"}, Limits(allow_steps=True)))

    def test_invalid_limits(self):
        for bad in (Limits(worst_smoothness="awful"), Limits(max_mtb_scale=7), Limits(max_mtb_imba=-1)):
            with self.assertRaises(RouteError):
                bad.validate()


class ScreenTest(unittest.TestCase):
    def test_each_distinct_tag_set_is_checked_once(self):
        # 2,000 segments of one way share one dict; a long mtb:scale list used
        # to be parsed four times for every segment.
        rough = {"highway": "path", "mtb:scale": "1-2;" * 60 + "3", "mtb:scale:imba": "1;" * 100 + "4"}
        xy = straight_xy(20_000, 10)
        calls = []
        real = surface.parse_mtb_scale

        def counting(value):
            calls.append(value)
            return real(value)

        with mock.patch.object(surface, "parse_mtb_scale", counting):
            res = screen(route_from_xy(xy, seg_tags=[rough] * (len(xy) - 1)))
        self.assertLessEqual(len(calls), 4)
        self.assertEqual(len(res.flagged), 1)
        self.assertAlmostEqual(res.flagged[0].length_m, 20_000, delta=1)
        self.assertIs(res.flagged[0].tags, rough)

    def test_shares_and_merged_stretches(self):
        xy = straight_xy(1000, 100)  # ten 100 m segments
        rough = {"highway": "path", "mtb:scale": "3"}
        tags = [{"highway": "residential"}] * 3 + [rough, rough] + [None] * 2 + [{"highway": "track", "smoothness": "silky"}] * 3
        res = screen(route_from_xy(xy, seg_tags=tags))
        self.assertAlmostEqual(res.total_m, 1000, delta=0.5)
        self.assertAlmostEqual(res.class_m["paved"], 300, delta=0.5)
        self.assertAlmostEqual(res.assumed_m["paved"], 300, delta=0.5)
        self.assertAlmostEqual(res.class_m["trail"], 200, delta=0.5)
        self.assertAlmostEqual(res.untagged_m, 200, delta=0.5)
        self.assertAlmostEqual(sum(res.class_m.values()), res.total_m, places=6)
        self.assertEqual(len(res.flagged), 1)
        self.assertAlmostEqual(res.flagged[0].start_m, 300, delta=0.5)
        self.assertAlmostEqual(res.flagged[0].length_m, 200, delta=0.5)
        self.assertEqual(res.unrecognized, ["smoothness=silky"])

    def test_unreadable_mtb_scale_is_reported_not_passed(self):
        xy = straight_xy(300, 100)
        tags = [{"highway": "path", "mtb:scale": "1-2", "access": "private"},
                {"highway": "path", "mtb:scale": "2 or 3"},
                {"highway": "path", "mtb:scale": "1"}]
        res = screen(route_from_xy(xy, seg_tags=tags))
        self.assertEqual(len(res.flagged), 1)
        self.assertEqual(len(res.flagged[0].reasons), 2)  # the range and the access tag
        self.assertEqual(res.unrecognized, ["mtb:scale=2 or 3"])

    def test_example_routes(self):
        loop = screen(load_route(os.path.join(EXAMPLES, "example-loop.gpx")))
        self.assertEqual(len(loop.flagged), 1)
        self.assertEqual(len(loop.flagged[0].reasons), 2)
        # The rough section is built from 38% to 41% of the loop.
        self.assertAlmostEqual(loop.flagged[0].start_m / loop.total_m, 0.38, delta=0.002)
        self.assertAlmostEqual(loop.flagged[0].end_m / loop.total_m, 0.41, delta=0.002)
        self.assertAlmostEqual(loop.untagged_m / loop.total_m, 0.05, delta=0.002)
        out_and_back = screen(load_route(os.path.join(EXAMPLES, "example-out-and-back.gpx")))
        self.assertEqual(out_and_back.flagged, [])
        self.assertEqual(out_and_back.untagged_m, 0.0)


if __name__ == "__main__":
    unittest.main()
