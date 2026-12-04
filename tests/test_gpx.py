"""Tests for reading GPX and BRouter-style GeoJSON routes."""

import json
import os
import time
import unittest
from unittest import mock

from route_planner import gpx
from route_planner.geo import RouteError
from route_planner.gpx import format_waytags, load_route, parse_waytags

from route_fixtures import EXAMPLES, TempDir, gpx_text


class WaytagsTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_waytags("highway=track surface=gravel"), {"highway": "track", "surface": "gravel"})

    def test_value_with_spaces_and_equals(self):
        tags = parse_waytags("name=Example Track 1 note=a=b")
        self.assertEqual(tags, {"name": "Example Track 1", "note": "a=b"})

    def test_a_value_of_many_words_parses_in_linear_time(self):
        # Each word used to copy the whole value so far: a 1 MB value took
        # seconds, and a 5 MB server answer minutes.
        for first in ("b", "\U0001f600"):  # one wide character made the copies four times larger
            with self.subTest(first=first):
                started = time.perf_counter()
                tags = parse_waytags("a=" + first + " x" * 500_000 + " c=d")
                self.assertLess(time.perf_counter() - started, 1.5)
                self.assertEqual(len(tags["a"]), len(first) + 2 * 500_000)
                self.assertEqual(tags["c"], "d")

    def test_junk_tokens_are_ignored(self):
        self.assertEqual(parse_waytags("  =x lonely  "), {})

    def test_format_round_trip(self):
        tags = {"highway": "path", "mtb:scale": "1"}
        self.assertEqual(parse_waytags(format_waytags(tags)), tags)
        self.assertEqual(format_waytags(None), "")


class GpxTest(unittest.TestCase):
    def test_reads_points_elevation_and_name(self):
        text = gpx_text([(0.2, 0.3, "100.5", None), (0.201, 0.3, "102", None), (0.202, 0.3, None, None)], name="Hill")
        with TempDir() as t:
            r = load_route(t.write("a.gpx", text))
        self.assertEqual(r.name, "Hill")
        self.assertEqual(len(r.points), 3)
        self.assertEqual(r.points[0].ele, 100.5)
        self.assertIsNone(r.points[2].ele)
        self.assertEqual(len(r.seg_tags), 2)
        self.assertAlmostEqual(r.length_m(), 222.39, places=1)

    def test_gpx_10_and_no_namespace(self):
        for ns in ("http://www.topografix.com/GPX/1/0", ""):
            text = gpx_text([(0.2, 0.3, "1", None), (0.2, 0.301, "2", None)], namespace=ns)
            with TempDir() as t:
                self.assertEqual(len(load_route(t.write("a.gpx", text)).points), 2)

    def test_waytags_carry_forward_and_reset(self):
        text = gpx_text(
            [
                (0.200, 0.3, "1", "highway=track surface=gravel"),
                (0.201, 0.3, "1", None),
                (0.202, 0.3, "1", "highway=path"),
                (0.203, 0.3, "1", ""),
                (0.204, 0.3, "1", None),
            ]
        )
        with TempDir() as t:
            r = load_route(t.write("a.gpx", text))
        self.assertEqual(r.seg_tags[0], {"highway": "track", "surface": "gravel"})
        self.assertEqual(r.seg_tags[1], {"highway": "track", "surface": "gravel"})
        self.assertEqual(r.seg_tags[2], {"highway": "path"})
        self.assertIsNone(r.seg_tags[3])
        self.assertTrue(r.has_tags())

    def test_several_segments_and_route_points(self):
        seg = '<trkseg><trkpt lat="0.2" lon="0.3"/><trkpt lat="0.21" lon="0.3"/></trkseg>'
        text = f'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk>{seg}{seg}</trk></gpx>'
        rte = '<gpx><rte><name>R</name><rtept lat="0.2" lon="0.3"/><rtept lat="0.2" lon="0.31"/></rte></gpx>'
        with TempDir() as t:
            self.assertEqual(len(load_route(t.write("a.gpx", text)).points), 4)
            r = load_route(t.write("b.gpx", rte))
        self.assertEqual((r.name, len(r.points)), ("R", 2))

    def test_waypoints_are_ignored_even_when_malformed(self):
        # No command uses <wpt>, so a broken one must not stop a good route loading.
        extra = '<wpt lat="0.2" lon="0.3"><name>Start</name></wpt><wpt lat="abc" lon="999"/>'
        text = gpx_text([(0.2, 0.3, "1", None), (0.21, 0.3, "1", None)], extra=extra)
        with TempDir() as t:
            r = load_route(t.write("a.gpx", text))
        self.assertEqual(len(r.points), 2)

    def test_rejects_bad_input_with_clear_errors(self):
        cases = {
            "not xml at all": "not a valid GPX",
            "<kml></kml>": "not <gpx>",
            "<gpx><trk><trkseg></trkseg></trk></gpx>": "no track points",
            '<gpx><trk><trkseg><trkpt lat="0.2" lon="0.3"/></trkseg></trk></gpx>': "fewer than two",
            '<gpx><trk><trkseg><trkpt lat="0.2" lon="0.3"/><trkpt lat="0.2" lon="0.3"/></trkseg></trk></gpx>': "no length",
            '<gpx><trk><trkseg><trkpt lat="95" lon="0.3"/><trkpt lat="0" lon="0"/></trkseg></trk></gpx>': "invalid lat",
            '<gpx><trk><trkseg><trkpt lat="0" lon="abc"/><trkpt lat="0" lon="0"/></trkseg></trk></gpx>': "invalid lon",
        }
        with TempDir() as t:
            for text, message in cases.items():
                with self.assertRaises(RouteError) as cm:
                    load_route(t.write("bad.gpx", text))
                self.assertIn(message, str(cm.exception))

    def test_rejects_entity_expansion_in_any_encoding(self):
        # Eight nested levels would expand to 10**8 bytes if they were ever parsed.
        entities = '<!ENTITY e0 "aaaaaaaaaa">' + "".join(
            f'<!ENTITY e{k} "{f"&e{k - 1};" * 10}">' for k in range(1, 8)
        )
        doc = (
            '<?xml version="1.0" encoding="{enc}"?><!DOCTYPE gpx [' + entities + "]>"
            '<gpx><metadata><name>&e7;</name></metadata><trk><trkseg>'
            '<trkpt lat="0.2" lon="0.3"/><trkpt lat="0.21" lon="0.3"/></trkseg></trk></gpx>'
        )
        variants = {
            "utf-8": doc.format(enc="UTF-8").encode("utf-8"),
            "utf-16le with BOM": b"\xff\xfe" + doc.format(enc="UTF-16").encode("utf-16-le"),
            "utf-16be with BOM": b"\xfe\xff" + doc.format(enc="UTF-16").encode("utf-16-be"),
            "utf-16le, no BOM": doc.format(enc="UTF-16").encode("utf-16-le"),
        }
        with TempDir() as t:
            for label, data in variants.items():
                with self.subTest(label):
                    # A byte search for "<!DOCTYPE" finds nothing in UTF-16 text.
                    self.assertEqual(b"<!DOCTYPE" in data, label == "utf-8")
                    path = os.path.join(t.path, "bomb.gpx")
                    with open(path, "wb") as fh:
                        fh.write(data)
                    with self.assertRaises(RouteError) as cm:
                        load_route(path)
                    self.assertIn("DTD", str(cm.exception))

    def test_rejects_a_harmless_dtd_too(self):
        doc = (
            '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE gpx [<!ENTITY n "Entity name">]>'
            '<gpx><metadata><name>&n;</name></metadata><trk><trkseg>'
            '<trkpt lat="0.2" lon="0.3"/><trkpt lat="0.21" lon="0.3"/></trkseg></trk></gpx>'
        )
        with TempDir() as t:
            path = os.path.join(t.path, "dtd.gpx")
            with open(path, "wb") as fh:
                fh.write(doc.encode("utf-16"))
            with self.assertRaises(RouteError) as cm:
                load_route(path)
        self.assertIn("DTD", str(cm.exception))

    def test_utf16_gpx_without_a_dtd_loads(self):
        text = gpx_text([(0.2, 0.3, "1", None), (0.21, 0.3, "2", None)], name="Wide")
        text = text.replace('encoding="UTF-8"', 'encoding="UTF-16"')
        with TempDir() as t:
            path = os.path.join(t.path, "wide.gpx")
            with open(path, "wb") as fh:
                fh.write(text.encode("utf-16"))
            r = load_route(path)
        self.assertEqual((r.name, len(r.points)), ("Wide", 2))

    def test_gps_glitch_and_oversized_route_are_refused(self):
        # A recorded track with one fix at 0,0 among points about 4,000 km away
        # (in the open South Atlantic, like every other test point).
        far = [(-30.0 + 0.001 * i, -20.0, "1", None) for i in range(5)]
        glitch = far[:2] + [(0.0, 0.0, "1", None)] + far[2:]
        with TempDir() as t:
            with self.assertRaises(RouteError) as cm:
                load_route(t.write("glitch.gpx", gpx_text(glitch)))
            self.assertIn("point 3", str(cm.exception))
            self.assertIn("GPS glitch", str(cm.exception))
            # 30 legs of 40 km each: no single jump is too long, but 1,200 km is.
            long_trip = [(0.0, 0.36 * i, "1", None) for i in range(31)]
            with self.assertRaises(RouteError) as cm:
                load_route(t.write("long.gpx", gpx_text(long_trip)))
            self.assertIn("single rides", str(cm.exception))

    def test_implausible_elevations_are_ignored_and_counted(self):
        pts = [(0.2, 0.3, "100", None), (0.201, 0.3, "1e308", None), (0.202, 0.3, "-1e308", None),
               (0.203, 0.3, "abc", None), (0.204, 0.3, "inf", None), (0.205, 0.3, "120", None)]
        with TempDir() as t:
            r = load_route(t.write("ele.gpx", gpx_text(pts)))
        self.assertEqual([p.ele for p in r.points], [100.0, None, None, None, None, 120.0])
        self.assertEqual(r.ignored_ele, 4)

    def test_missing_and_oversized_files(self):
        with self.assertRaises(RouteError) as cm:
            load_route(os.path.join(EXAMPLES, "no-such-file.gpx"))
        self.assertIn("cannot read", str(cm.exception))
        with self.assertRaises(RouteError) as cm:
            load_route(EXAMPLES)  # a folder
        self.assertIn("not a regular file", str(cm.exception))
        with mock.patch.object(gpx, "MAX_FILE_BYTES", 10):
            with self.assertRaises(RouteError) as cm:
                load_route(os.path.join(EXAMPLES, "example-loop.gpx"))
        self.assertIn("limit", str(cm.exception))

    @unittest.skipUnless(os.name == "posix" and os.path.exists("/dev/zero"), "needs /dev/zero and named pipes")
    def test_devices_and_pipes_are_refused_without_reading(self):
        # /dev/zero reports size 0 and never ends; a named pipe would block on open.
        with self.assertRaises(RouteError) as cm:
            load_route("/dev/zero")
        self.assertIn("not a regular file", str(cm.exception))
        with TempDir() as t:
            fifo = os.path.join(t.path, "pipe.gpx")
            os.mkfifo(fifo)
            with self.assertRaises(RouteError) as cm:
                load_route(fifo)
        self.assertIn("not a regular file", str(cm.exception))


def _feature(coords, messages=None, extra_features=()):
    props = {"name": "Routed"}
    if messages is not None:
        props["messages"] = messages
    feats = [{"type": "Feature", "properties": props, "geometry": {"type": "LineString", "coordinates": coords}}]
    return json.dumps({"type": "FeatureCollection", "features": feats + list(extra_features)})


HEADER = ["Longitude", "Latitude", "Elevation", "Distance", "CostPerKm", "WayTags", "NodeTags"]


class GeoJsonTest(unittest.TestCase):
    coords = [[0.300000, 0.200000, 10], [0.300000, 0.201000, 11], [0.300000, 0.202000, 12], [0.300000, 0.203000, 13]]

    def test_messages_matched_by_coordinates(self):
        messages = [
            HEADER,
            ["300000", "201000", "11", "111", "0", "highway=residential surface=asphalt", ""],
            ["300000", "203000", "13", "222", "0", "highway=track tracktype=grade2", ""],
        ]
        with TempDir() as t:
            r = load_route(t.write("r.geojson", _feature(self.coords, messages)))
        self.assertEqual(r.name, "Routed")
        self.assertEqual(r.points[1].ele, 11)
        self.assertEqual(r.seg_tags[0], {"highway": "residential", "surface": "asphalt"})
        self.assertEqual(r.seg_tags[1], {"highway": "track", "tracktype": "grade2"})
        self.assertEqual(r.seg_tags[2], {"highway": "track", "tracktype": "grade2"})

    def test_messages_matched_by_distance_without_coordinates(self):
        messages = [["Distance", "WayTags"], ["222", "highway=path"], ["111", "highway=track"]]
        with TempDir() as t:
            r = load_route(t.write("r.json", _feature(self.coords, messages)))
        self.assertEqual([t and t["highway"] for t in r.seg_tags], ["path", "path", "track"])

    def test_bad_messages_table(self):
        with TempDir() as t:
            with self.assertRaises(RouteError) as cm:
                load_route(t.write("r.json", _feature(self.coords, [["Distance"], ["10"]])))
            self.assertIn("WayTags", str(cm.exception))
            with self.assertRaises(RouteError):
                load_route(t.write("r.json", _feature(self.coords, [["Distance", "WayTags"], ["x", "a=b"]])))

    def test_point_features_are_ignored_and_multilinestring(self):
        point = {"type": "Feature", "properties": {"name": "via"}, "geometry": {"type": "Point", "coordinates": [0.3, 0.2]}}
        broken = {"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": ["x", 999]}}
        doc = {
            "type": "Feature",
            "properties": {},
            "geometry": {"type": "MultiLineString", "coordinates": [self.coords[:2], self.coords[2:]]},
        }
        with TempDir() as t:
            r = load_route(t.write("r.geojson", _feature(self.coords, None, [point, broken])))
            self.assertEqual(len(r.points), 4)
            self.assertTrue(all(tag is None for tag in r.seg_tags))
            r2 = load_route(t.write("m.geojson", json.dumps(doc)))
        self.assertEqual(len(r2.points), 4)

    def test_byte_order_mark_and_bad_distance(self):
        with TempDir() as t:
            path = os.path.join(t.path, "bom.geojson")
            with open(path, "wb") as fh:
                fh.write(b"\xef\xbb\xbf" + _feature(self.coords).encode("utf-8"))
            self.assertEqual(len(load_route(path).points), 4)
            with self.assertRaises(RouteError) as cm:
                load_route(t.write("r.json", _feature(self.coords, [["Distance", "WayTags"], ["NaN", "a=b"]])))
        self.assertIn("non-numeric Distance", str(cm.exception))

    def test_not_a_route(self):
        with TempDir() as t:
            cases = (
                ("{broken", "not valid JSON"),
                ('{"type": "Point"}', "Feature"),
                ("[" * 200000, "nested too deeply"),
                # 3.11+ refuses this itself; 3.9 took 8 s to read it, then printed it back.
                ('{"type": ' + "9" * 800_000 + "}", "longer than 1,000 characters"),
                ('{"type": 1.' + "5" * 2000 + "}", "longer than 1,000 characters"),
            )
            for text, message in cases:
                with self.assertRaises(RouteError) as cm:
                    load_route(t.write("x.json", text))
                self.assertIn(message, str(cm.exception))
                self.assertLess(len(str(cm.exception)), 300)

    def test_huge_integers_in_the_messages_table(self):
        # float() of a JSON integer this long raises OverflowError, not ValueError.
        huge = int("9" * 400)
        with TempDir() as t:
            with self.assertRaises(RouteError) as cm:
                load_route(t.write("d.json", _feature(self.coords, [["Distance", "WayTags"], [huge, "a=b"]])))
            self.assertIn("messages row 2 has a non-numeric Distance", str(cm.exception))
            # A huge Latitude cannot match a point, so the rows fall back to distances.
            messages = [HEADER, ["300000", huge, "11", "222", "0", "highway=path", ""],
                        ["300000", "203000", "13", "111", "0", "highway=track", ""]]
            r = load_route(t.write("c.json", _feature(self.coords, messages)))
        self.assertEqual([tag["highway"] for tag in r.seg_tags], ["path", "path", "track"])

    def test_absurd_geojson_elevations_are_ignored(self):
        coords = [[0.3, 0.2, 10], [0.3, 0.201, 1e308], [0.3, 0.202, -1e308], [0.3, 0.203, 13]]
        with TempDir() as t:
            r = load_route(t.write("e.geojson", _feature(coords)))
        self.assertEqual([p.ele for p in r.points], [10.0, None, None, 13.0])
        self.assertEqual(r.ignored_ele, 2)

    def test_example_routed_file_is_fully_tagged(self):
        r = load_route(os.path.join(EXAMPLES, "example-loop-routed.geojson"))
        self.assertGreater(len(r.points), 1000)
        self.assertTrue(all(r.seg_tags))


if __name__ == "__main__":
    unittest.main()
