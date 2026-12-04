"""Tests for find: waypoints, the search and its ranking, the HTTP client, and the command.

The search runs against tests/fake_brouter.py; the HTTP client against a
server on 127.0.0.1. Nothing here uses the internet.
"""

import http.server
import json
import math
import os
import socket
import threading
import time
import types
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from route_planner import search
from route_planner.geo import M_PER_MILE, LocalProjection, RouteError, haversine_m
from route_planner.gpx import Route, TrackPoint, load_route, route_from_bytes, route_gpx_text
from route_planner.search import (
    KINDS,
    AnswerError,
    NetworkError,
    compass,
    headings,
    http_fetch,
    loop_waypoints,
    out_and_back_waypoints,
)

import fake_brouter
from fake_brouter import FakeRouter
from route_fixtures import ORIGIN, TempDir
from test_cli import run_cli

TARGET = 20_000.0  # meters


def run(router=None, **kw):
    kw.setdefault("sleep", lambda s: None)
    return search.search(ORIGIN, kw.pop("target", TARGET), kw.pop("kind", KINDS["gravel"]),
                         fetch=router or FakeRouter(), **kw)


def bearing(a, b) -> float:
    x, y = LocalProjection(*a).to_xy(*b)
    return math.degrees(math.atan2(x, y)) % 360


class WaypointTest(unittest.TestCase):
    def test_loop_is_a_square_through_the_start_in_the_given_direction(self):
        for h in headings(8):
            pts = loop_waypoints(ORIGIN, h, 10_000.0)
            self.assertEqual(pts[0], ORIGIN)
            self.assertEqual(pts[-1], ORIGIN)
            self.assertEqual(len(pts), 5)
            perimeter = sum(haversine_m(*a, *b) for a, b in zip(pts, pts[1:]))
            self.assertAlmostEqual(perimeter, 10_000.0, delta=5.0)
            sides = [haversine_m(*a, *b) for a, b in zip(pts, pts[1:])]
            self.assertAlmostEqual(max(sides), min(sides), delta=2.0)
            # the corner opposite the start lies in the chosen direction
            self.assertAlmostEqual((bearing(ORIGIN, pts[2]) - h + 180) % 360 - 180, 0.0, delta=0.1)
            # clockwise: the first corner is to the left of the direction
            self.assertAlmostEqual((bearing(ORIGIN, pts[1]) - (h - 45) + 180) % 360 - 180, 0.0, delta=0.1)

    def test_out_and_back_turns_at_half_the_length(self):
        pts = out_and_back_waypoints(ORIGIN, 90.0, 8_000.0)
        self.assertEqual(len(pts), 3)
        self.assertEqual(pts[0], pts[-1])
        self.assertAlmostEqual(haversine_m(*pts[0], *pts[1]), 4_000.0, delta=2.0)
        self.assertAlmostEqual(bearing(ORIGIN, pts[1]), 90.0, delta=0.1)

    def test_compass_and_headings(self):
        self.assertEqual([compass(h) for h in headings(8)], ["N", "NE", "E", "SE", "S", "SW", "W", "NW"])
        self.assertEqual(compass(359.0), "N")
        self.assertEqual(len(headings(16)), 16)
        for bad in (0, 17):
            with self.assertRaises(RouteError):
                headings(bad)


class SearchTest(unittest.TestCase):
    def test_every_direction_is_tried_once_when_the_first_guess_is_close(self):
        router = FakeRouter(detour=1.25)
        res = run(router)
        self.assertEqual(res.requests, 8)
        self.assertEqual(len(router.urls), 8)
        self.assertEqual(len(res.rides), 8)
        for ride in res.rides:
            self.assertTrue(ride.within_tolerance, ride.direction)
            self.assertIn("profile=gravel", router.urls[0])

    def test_a_ride_off_the_target_is_asked_again_rescaled(self):
        router = FakeRouter(detour=2.0)  # the first guess (1.3) gives rides 54% too long
        res = run(router)
        self.assertEqual(res.requests, 9)  # one retry; later directions start from the learned factor
        first = next(r for r in res.rides if r.direction == "N")
        self.assertEqual(first.attempts, 2)
        for ride in res.rides:
            self.assertTrue(ride.within_tolerance, ride.direction)
            self.assertAlmostEqual(ride.distance_m / TARGET, 1.0, delta=0.03)

    def test_the_request_limit_is_kept_and_reported(self):
        router = FakeRouter(detour=2.0)
        res = run(router, max_requests=8)
        self.assertEqual(len(router.urls), 8)  # no retry, because it would leave a later direction untried
        self.assertEqual(res.not_tried, [])
        res = run(FakeRouter(), max_requests=3)
        self.assertEqual(res.requests, 3)
        self.assertEqual(res.not_tried, ["SE", "S", "SW", "W", "NW"])

    def test_flagged_rides_rank_last_and_the_preferred_surface_first(self):
        res = run(FakeRouter())
        ranked = res.listed
        flags = [r.needs_attention for r in ranked]
        self.assertEqual(flags, sorted(flags))  # every unflagged ride before every flagged one
        south = next(r for r in res.rides if r.direction == "S")
        self.assertTrue(south.needs_attention)
        self.assertIn("mtb:scale=3", " ".join(south.screen.flagged[0].reasons))
        east = next(r for r in res.rides if r.direction == "E")
        north = next(r for r in res.rides if r.direction == "N")
        self.assertGreater(north.prefer_share, east.prefer_share)
        self.assertLess(north.rank, east.rank)
        self.assertEqual([r.rank for r in ranked], list(range(1, len(ranked) + 1)))

    def test_road_rides_prefer_paved(self):
        res = run(FakeRouter(), kind=KINDS["road"])
        self.assertIn("profile=fastbike", search.brouter_api_url(res.rides[0].waypoints, res.profile, res.server))
        unflagged = [r for r in res.listed if not r.needs_attention]
        self.assertIn(unflagged[0].direction, ("E", "NE", "SE"))

    def test_out_and_backs(self):
        res = run(FakeRouter(), shape="out-and-back", directions=4)
        for ride in res.rides:
            self.assertEqual(ride.shape.kind, "out-and-back", ride.direction)
            self.assertTrue(ride.within_tolerance)

    def test_the_same_ride_from_two_directions_is_listed_once(self):
        router = FakeRouter()
        same = router.route_bytes(loop_waypoints(ORIGIN, 0.0, TARGET / 1.25))
        res = run(FakeRouter(answer=lambda url, n: same))
        self.assertEqual(len(res.listed), 1)
        self.assertEqual(len(res.duplicates), 7)
        self.assertTrue(all(r.duplicate_of == 1 for r in res.duplicates))

    def test_a_direction_with_a_bad_answer_is_skipped_with_the_reason(self):
        far = FakeRouter().route_bytes(
            [LocalProjection(*ORIGIN).to_latlon(0, 50_000), LocalProjection(*ORIGIN).to_latlon(5_000, 55_000)]
        )

        def answer(url, n):
            if n == 2:
                raise AnswerError("the server answered HTTP 500: target island detected")
            if n == 3:
                return b"operation killed by thread-priority-watchdog"
            if n == 4:
                return far
            if n == 5:
                return b'{"type": "FeatureCollection", "features": [}'
            return None

        res = run(FakeRouter(answer=answer))
        reasons = {s.direction: s.reason for s in res.failed}
        self.assertEqual(sorted(reasons), ["E", "NE", "S", "SE"])
        self.assertIn("target island", reasons["NE"])
        self.assertIn("did not send GeoJSON: operation killed", reasons["E"])
        self.assertIn("within 5 km of the start", reasons["SE"])
        self.assertIn("not valid JSON", reasons["S"])
        self.assertEqual(len(res.rides), 4)

    def test_no_ride_at_all_is_an_error(self):
        def answer(url, n):
            raise AnswerError("the server answered HTTP 500: no track found")

        with self.assertRaisesRegex(RouteError, "no ride found .*no track found"):
            run(FakeRouter(answer=answer))

    def test_a_server_that_cannot_be_reached_stops_the_search(self):
        def down(url, n):
            raise NetworkError("cannot reach example.invalid: name not known")

        with self.assertRaises(NetworkError):
            run(FakeRouter(answer=down))

        def drops(url, n):
            if n >= 3:
                raise NetworkError("example.invalid did not answer within 60 seconds")
            return None

        router = FakeRouter(answer=drops)
        res = run(router)
        self.assertEqual(len(router.urls), 3)  # it stops asking once the server is gone
        self.assertEqual(sorted(r.direction for r in res.rides), ["N", "NE"])
        self.assertEqual(res.failed, [])
        self.assertIn("did not answer", res.stopped)
        self.assertEqual(res.not_tried, ["E", "SE", "S", "SW", "W", "NW"])

        def drops_on_retry(url, n):
            if n >= 2:
                raise NetworkError("example.invalid did not answer within 60 seconds")
            return None

        router = FakeRouter(detour=2.0, answer=drops_on_retry)  # the first ride is too long, so it is retried
        res = run(router)
        self.assertEqual([r.direction for r in res.rides], ["N"])  # kept, not also reported as failed
        self.assertEqual(res.failed, [])
        self.assertEqual(res.not_tried, ["NE", "E", "SE", "S", "SW", "W", "NW"])

    def test_it_pauses_between_requests(self):
        pauses = []
        run(FakeRouter(), sleep=pauses.append, pause_s=1.5)
        self.assertEqual(pauses, [1.5] * 7)

    def test_bad_settings_are_refused(self):
        for kw in ({"target": 100.0}, {"target": float("nan")}, {"shape": "spiral"}, {"max_requests": 0},
                   {"max_requests": 41}, {"tolerance": 0.0}, {"directions": 0}, {"pause_s": 61.0},
                   {"pause_s": float("inf")}, {"pause_s": -1.0}, {"profile": ""}, {"server": "ftp://x/"}):
            router = FakeRouter()
            with self.subTest(kw=kw), self.assertRaises(RouteError):
                run(router, **kw)
            self.assertEqual(router.urls, [])  # refused before anything is sent

    def test_the_same_failure_three_times_ends_the_search(self):
        def answer(url, n):
            raise AnswerError("the server answered HTTP 400: profile gravel does not exist")

        router = FakeRouter(answer=answer)
        with self.assertRaisesRegex(RouteError, r"^no ride found \(the server answered HTTP 400: profile gravel does not exist\)$"):
            run(router, directions=16)
        self.assertEqual(len(router.urls), 3)

        def later(url, n):
            if n >= 2:
                raise AnswerError("the server answered HTTP 400: profile gravel does not exist")
            return None

        router = FakeRouter(answer=later)
        res = run(router)
        self.assertEqual(len(router.urls), 4)
        self.assertEqual(res.stopped, "3 directions in a row failed the same way")
        self.assertEqual([s.direction for s in res.failed], ["NE", "E", "SE"])
        self.assertEqual(res.not_tried, ["S", "SW", "W", "NW"])

    def test_different_failures_do_not_end_the_search(self):
        def answer(url, n):
            if n < 8:
                raise AnswerError(f"the server answered HTTP 500: no track found for request {n}")
            return None

        router = FakeRouter(answer=answer)
        res = run(router)
        self.assertEqual(len(router.urls), 8)
        self.assertIsNone(res.stopped)
        self.assertEqual(len(res.rides), 1)

    def test_an_answer_that_is_not_the_ride_asked_for_is_refused(self):
        router = FakeRouter()
        huge = router.route_bytes(loop_waypoints(ORIGIN, 0.0, 5 * TARGET))  # more than four times the target

        def answer(url, n):
            return huge if n == 1 else None

        res = run(FakeRouter(answer=answer))
        self.assertEqual(res.failed[0].direction, "N")
        self.assertRegex(res.failed[0].reason, r"the answer is \d+ times the target length")
        with mock.patch.object(search, "MAX_ANSWER_POINTS", 100):
            with self.assertRaisesRegex(RouteError, "points, more than the 100 this tool accepts"):
                run(FakeRouter())
        with mock.patch.object(search, "MAX_ANSWER_BYTES", 1000):
            with self.assertRaisesRegex(RouteError, "the answer is larger than"):
                run(FakeRouter())

    def test_long_server_messages_are_cut(self):
        def answer(url, n):
            return b'{"type": "Feature", "geometry": {"type": "LineString", "coordinates": [["' + b"9" * 500_000 + b'", 0]]}}'

        with self.assertRaises(RouteError) as caught:
            run(FakeRouter(answer=answer))
        self.assertLess(len(str(caught.exception)), 400)

    def test_an_answer_with_too_many_way_tags_is_refused(self):
        many = {f"k{i}": "v" for i in range(40)}
        with mock.patch.dict(fake_brouter.TAGS, {k: dict(many) for k in fake_brouter.TAGS}):
            with mock.patch.object(search, "MAX_ANSWER_TAGS", 39):  # one row already carries 40
                with self.assertRaisesRegex(RouteError, r"way tags, more than the 39 this tool accepts"):
                    run(FakeRouter(), directions=1)
            self.assertEqual(len(run(FakeRouter(), directions=1).rides), 1)  # within the real limit

    def test_rows_with_the_same_tags_share_one_dict(self):
        res = run(FakeRouter(), directions=1)
        tags = [t for t in res.rides[0].route.seg_tags if t]
        self.assertGreater(len(tags), 50)
        self.assertLessEqual(len({id(t) for t in tags}), len(fake_brouter.TAGS))

    def test_a_search_stops_starting_requests_after_its_time_limit(self):
        now = [0.0]

        def clock():
            now[0] += 100.0  # each look at the clock is 100 s later
            return now[0]

        router = FakeRouter()
        res = run(router, clock=clock)
        self.assertIn(f"{search.SEARCH_DEADLINE_S / 60:g}-minute limit", res.stopped)
        self.assertGreater(len(res.rides), 0)
        self.assertGreater(len(res.not_tried), 0)
        self.assertLess(len(router.urls), 8)

    def test_way_tags_from_the_server_are_reduced_to_what_a_map_can_hold(self):
        hostile = {
            "highway": "track",
            "surface": "gra\x1b[31mvel\u202e  \ud800 fine",
            "mtb:scale": "6;" * 5000,
            "bad key": "x",
            "\x01": "y",
            "empty": "\x00\x1f",
        }
        hostile.update({f"k{i}": "v" for i in range(200)})
        with mock.patch.dict(fake_brouter.TAGS, {k: dict(hostile) for k in fake_brouter.TAGS}):
            res = run(FakeRouter(), directions=1)
        ride = res.rides[0]
        tags = ride.route.seg_tags[0]
        self.assertEqual(tags["surface"], "gra[31mvel fine")
        self.assertEqual(search._clean_tags({"name": "Caf\u0378\U0001faa8x"})["name"], "Caf\u0378\U0001faa8x")
        self.assertEqual(len(tags["mtb:scale"]), 255)
        self.assertNotIn("bad key", tags)
        self.assertNotIn("empty", tags)
        self.assertEqual(len(tags), search.MAX_TAGS_PER_STRETCH)
        self.assertTrue(all(search._TAG_KEY.fullmatch(k) for k in tags))
        # what was screened is what a saved file holds
        back = route_from_bytes(route_gpx_text(ride.route, "ride").encode("utf-8"), "written")
        self.assertEqual(back.seg_tags, ride.route.seg_tags)

    def test_the_check_for_repeats_has_a_work_limit(self):
        same = FakeRouter().route_bytes(loop_waypoints(ORIGIN, 0.0, TARGET / 1.25))
        with mock.patch.object(search, "DUPLICATE_WORK", 50):
            res = run(FakeRouter(answer=lambda url, n: same))
        self.assertTrue(res.repeats_unchecked)
        self.assertGreater(len(res.listed), 1)  # not proven to be repeats, so they stay listed
        res = run(FakeRouter(answer=lambda url, n: same))
        self.assertFalse(res.repeats_unchecked)
        self.assertEqual(len(res.listed), 1)

    def test_many_laps_of_a_tiny_circuit_do_not_stall_the_search(self):
        proj = LocalProjection(*ORIGIN)
        square = [(0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)]
        laps = [proj.to_latlon(*square[i % 4]) for i in range(4 * 125 + 1)]  # 125 laps, 20 km: the target length
        pts = [fake_brouter.SyntheticRoute("laps", laps, [300.0] * len(laps), [300.0] * len(laps),
                                           [{"highway": "track", "surface": "gravel"}] * (len(laps) - 1))]
        body = fake_brouter.geojson_text(pts[0]).encode("utf-8")
        started = time.monotonic()
        with mock.patch.object(search, "DUPLICATE_WORK", 200_000):
            res = run(FakeRouter(answer=lambda url, n: body), directions=16)
        self.assertLess(time.monotonic() - started, 20.0)
        self.assertEqual(len(res.rides), 16)

    def test_the_work_limit_holds_inside_one_crowded_cell(self):
        # 5,000 short segments 60 m from the samples: in reach of the search, never within 50 m.
        crowded = [(k * 0.01, 60.0) for k in range(5001)]
        index = search.SegmentIndex(crowded)
        samples = [(25.0, 0.0, 0.0)] * 1000
        calls = []
        real = search.point_segment_m

        def counting(*args):
            calls.append(1)
            return real(*args)

        for share_met, line in ((False, crowded), (True, [(k * 0.01, 10.0) for k in range(5001)])):
            calls.clear()
            index = search.SegmentIndex(line)
            with mock.patch.object(search, "point_segment_m", counting):
                self.assertFalse(search._follows(samples, index, search._Work(1000)))
            self.assertLessEqual(len(calls), 1001)
        self.assertTrue(search._follows(samples, index, search._Work(10_000)))  # near, and inside the budget

    def test_duplicate_share_rounding(self):
        index = search.SegmentIndex([(0.0, 0.0), (1000.0, 0.0)])
        near, far = (500.0, 10.0, 0.0), (500.0, 500.0, 0.0)
        work = search._Work(10_000)
        self.assertTrue(search._follows([near] * 4 + [far], index, work))  # exactly 80%
        self.assertFalse(search._follows([near] * 3 + [far] * 2, index, work))
        self.assertFalse(search._follows([], index, work))


class GpxWriterTest(unittest.TestCase):
    def test_round_trip_keeps_points_elevation_and_tags(self):
        res = run(FakeRouter(), directions=1)
        route = res.rides[0].route
        text = route_gpx_text(route, "gravel loop 1 <N> & more")
        back = route_from_bytes(text.encode("utf-8"), "written")
        self.assertEqual(len(back.points), len(route.points))
        for p, q in zip(route.points, back.points):
            self.assertAlmostEqual(p.lat, q.lat, places=6)
            self.assertAlmostEqual(p.ele, q.ele, delta=0.051)  # written to 0.1 m
        self.assertEqual(back.seg_tags, route.seg_tags)
        self.assertEqual(back.name, "gravel loop 1 <N> & more")

    def test_the_creator_attribute_is_escaped_once(self):
        route = Route("r", [TrackPoint(0.2, 0.3, None), TrackPoint(0.21, 0.3, None)], [None])
        root = ET.fromstring(route_gpx_text(route, "n", creator='Tom & "Jerry" <x>'))
        self.assertEqual(root.get("creator"), 'Tom & "Jerry" <x>')

    def test_characters_xml_cannot_hold_are_dropped(self):
        route = Route("bad\x01name", [TrackPoint(0.2, 0.3, None), TrackPoint(0.21, 0.3, None)],
                      [{"highway": "track\x1b[31m", "note": "a<b"}])
        back = route_from_bytes(route_gpx_text(route, "n\x00ame").encode("utf-8"), "written")
        self.assertEqual(back.name, "name")
        self.assertEqual(back.seg_tags[0], {"highway": "track[31m", "note": "a<b"})


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server's name)
        server = self.server
        server.paths.append(self.path)
        server.agents.append(self.headers.get("User-Agent"))
        server.headers_seen.append(dict(self.headers.items()))
        status, headers, body = server.reply
        time.sleep(getattr(server, "delay", 0.0))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class HttpFetchTest(unittest.TestCase):
    """http_fetch against a server on 127.0.0.1 (no internet)."""

    def setUp(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        self.server.paths, self.server.agents, self.server.headers_seen = [], [], []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/brouter"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_an_answer_is_returned(self):
        self.server.reply = (200, {}, b'{"type": "FeatureCollection"}')
        self.assertEqual(http_fetch(self.base + "?lonlats=1,2|3,4"), b'{"type": "FeatureCollection"}')
        self.assertEqual(self.server.paths, ["/brouter?lonlats=1,2|3,4"])
        self.assertTrue(self.server.agents[0].startswith("gravel-route-planner/"))

    def test_an_error_answer_keeps_the_server_message(self):
        self.server.reply = (500, {}, b"java.lang.IllegalArgumentException:\n  no track found at pass=0")
        with self.assertRaisesRegex(AnswerError, "HTTP 500: java.lang.IllegalArgumentException: no track found"):
            http_fetch(self.base)

    def test_redirects_are_refused(self):
        for status, target in ((301, "http://example.invalid/elsewhere"), (302, "http://example.invalid/elsewhere"),
                               (307, "/brouter2"), (308, "http://example.invalid/elsewhere"),
                               (302, "file:///etc/hosts")):
            self.server.reply = (status, {"Location": target}, b"")
            with self.subTest(status=status, target=target):
                with self.assertRaisesRegex(NetworkError, f"redirected the request \\(HTTP {status}\\)") as caught:
                    http_fetch(self.base)
                self.assertNotIn("example.invalid", str(caught.exception))
        self.assertEqual(len(self.server.paths), 5)  # one request each: nothing was followed

    def test_a_busy_server_stops_the_search(self):
        for status in (429, 503):
            self.server.reply = (status, {"Retry-After": "120"}, b"slow down")
            with self.subTest(status=status), self.assertRaisesRegex(NetworkError, f"busy or limiting requests \\(HTTP {status}\\)"):
                http_fetch(self.base)

    def test_proxy_settings_are_ignored(self):
        dead = "http://127.0.0.1:9"  # nothing listens here; a request sent through it would fail
        env = {k: dead for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")}
        self.server.reply = (200, {}, b"{}")
        with mock.patch.dict(os.environ, env):
            self.assertEqual(http_fetch(self.base), b"{}")
        self.assertEqual(self.server.paths, ["/brouter"])

    def test_a_slow_answer_meets_the_deadline_for_the_whole_request(self):
        self.server.reply = (200, {}, b"{}")
        self.server.delay = 1.5
        started = time.monotonic()
        with self.assertRaisesRegex(NetworkError, "127.0.0.1 took longer than 0.3 seconds to answer"):
            http_fetch(self.base, timeout=5, deadline=0.3)
        self.assertLess(time.monotonic() - started, 1.2)

    def test_each_read_has_its_own_timeout(self):
        self.server.reply = (200, {}, b"{}")
        self.server.delay = 1.5
        started = time.monotonic()
        with self.assertRaises(NetworkError):
            http_fetch(self.base, timeout=0.3, deadline=5)
        self.assertLess(time.monotonic() - started, 1.2)

    def test_an_endless_answer_is_cut_at_the_limit(self):
        stop = threading.Event()

        class Endless(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.end_headers()  # no length: the body runs until the server closes it
                try:
                    while not stop.is_set():
                        self.wfile.write(b"x" * 4096)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Endless)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            started = time.monotonic()
            with self.assertRaisesRegex(AnswerError, "larger than"):
                http_fetch(f"http://127.0.0.1:{server.server_address[1]}/brouter", limit=100_000, deadline=3)
            self.assertLess(time.monotonic() - started, 2.0)
        finally:
            stop.set()
            server.shutdown()
            server.server_close()

    def test_what_a_request_carries(self):
        self.server.reply = (200, {}, b"{}")
        http_fetch(self.base + "?lonlats=1,2|3,4&profile=gravel")
        sent = self.server.headers_seen[0]
        self.assertEqual(sorted(k.lower() for k in sent), ["accept", "accept-encoding", "connection", "host", "user-agent"])
        self.assertRegex(sent["User-Agent"], r"^gravel-route-planner/\d+\.\d+\.\d+$")

    def test_an_oversized_answer_is_refused(self):
        self.server.reply = (200, {}, b"x" * 2048)
        with self.assertRaisesRegex(AnswerError, "larger than"):
            http_fetch(self.base, limit=1024)

    def test_only_http_and_https(self):
        for url in ("file:///etc/passwd", "ftp://127.0.0.1/x", "http:///nohost", "http://[::1/brouter"):
            with self.subTest(url=url), self.assertRaises(NetworkError):
                http_fetch(url)

    def test_nothing_listening(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()  # the port is free again, and nothing listens on it
        with self.assertRaisesRegex(NetworkError, "cannot reach 127.0.0.1"):
            http_fetch(f"http://127.0.0.1:{port}/brouter", timeout=5)


class FindCommandTest(unittest.TestCase):
    def find(self, *extra, router=None):
        router = router or FakeRouter()
        no_sleep = types.SimpleNamespace(sleep=lambda seconds: None, monotonic=time.monotonic)  # a pause that slips through fails fast
        with mock.patch.object(search, "http_fetch", router), mock.patch.object(search, "time", no_sleep):
            code, out, err = run_cli("find", "--near", f"{ORIGIN[0]},{ORIGIN[1]}", "--km", "20", "--pause", "0", *extra)
        return code, out, err, router

    def test_text_output(self):
        code, out, err, router = self.find("--rides", "examples/reference-rides.csv")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Gravel loops of about 12.4 mi (20.0 km) from 0.20000,0.30000", out)
        self.assertIn("8 directions, 8 requests to https://brouter.de/brouter (profile gravel)", out)
        self.assertRegex(out, r"\n   1  (N|NW|W) +1[12]\.\d mi +\d+ ft +100%")
        self.assertIn("time", out)
        self.assertIn("brouter-web/#map=", out)
        self.assertIn("Sent to the server: each request's waypoints, the profile name and this tool's name and version", out)
        self.assertIn("Not listed: 3 more not shown (raise --top)", out)
        self.assertNotIn("mtb:scale=3", out)  # the flagged rides rank 6 to 8
        code, out, err, router = self.find("--top", "8")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"#[678] flagged mile [\d.]+ to [\d.]+ \([\d.]+ mi\): mtb:scale=3 is above your limit of 1")

    def test_json_output(self):
        code, out, err, router = self.find("--json", "--top", "8")
        d = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(len(d["rides"]), 8)
        self.assertEqual(d["requests"], 8)
        self.assertEqual([r["rank"] for r in d["rides"]], list(range(1, 9)))
        self.assertIsNone(d["rides"][0]["minutes"])
        self.assertAlmostEqual(sum(d["rides"][0]["surface_share"].values()), 1.0, places=6)

    def test_save_dir_writes_gpx_that_report_reads(self):
        with TempDir() as t:
            code, out, err, router = self.find("--save-dir", t.path, "--top", "2")
            self.assertEqual(code, 0)
            self.assertEqual(sorted(os.listdir(t.path)), ["ride-1.gpx", "ride-2.gpx"])
            self.assertIn(f"Saved ride-1.gpx to ride-2.gpx in {t.path}", out)
            route = load_route(os.path.join(t.path, "ride-1.gpx"))
            self.assertTrue(route.has_tags())
            code, out, err = run_cli("report", os.path.join(t.path, "ride-1.gpx"))
            self.assertEqual(code, 0, out + err)
            # a second run will not overwrite without --force, and sends nothing
            code, out, err, router = self.find("--save-dir", t.path, "--top", "2")
            self.assertEqual(code, 2)
            self.assertIn("already has ride-1.gpx, ride-2.gpx", err)
            self.assertEqual(router.urls, [])
            code, out, err, router = self.find("--save-dir", t.path, "--top", "2", "--force")
            self.assertEqual(code, 0)

    def test_force_replaces_and_removes_files_from_an_earlier_search(self):
        with TempDir() as t:
            code, out, err, router = self.find("--save-dir", t.path)
            self.assertEqual(sorted(os.listdir(t.path)), [f"ride-{k}.gpx" for k in range(1, 6)])
            t.write("notes.txt", "mine")
            code, out, err, router = self.find("--save-dir", t.path, "--force", "--directions", "1")
            self.assertEqual(code, 0, err)
            self.assertEqual(sorted(os.listdir(t.path)), ["notes.txt", "ride-1.gpx"])
            self.assertIn("Removed from an earlier search: ride-2.gpx, ride-3.gpx, ride-4.gpx, ride-5.gpx", out)
            # without --force, any ride file in the folder stops the run, even one this run would not write
            os.rename(os.path.join(t.path, "ride-1.gpx"), os.path.join(t.path, "ride-9.gpx"))
            code, out, err, router = self.find("--save-dir", t.path, "--top", "1")
            self.assertEqual(code, 2)
            self.assertIn("already has ride-9.gpx", err)
            self.assertEqual(router.urls, [])

    def test_a_dangling_link_is_not_replaced_without_force(self):
        with TempDir() as t:
            os.symlink(os.path.join(t.path, "missing-target"), os.path.join(t.path, "ride-1.gpx"))
            code, out, err, router = self.find("--save-dir", t.path)
            self.assertEqual(code, 2)
            self.assertIn("already has ride-1.gpx", err)
            self.assertEqual(router.urls, [])
            self.assertFalse(os.path.exists(os.path.join(t.path, "missing-target")))

    def test_a_file_that_appears_during_the_search_is_not_overwritten(self):
        with TempDir() as t:
            def answer(url, n):
                if n == 8:
                    t.write("ride-2.gpx", "someone else's")
                return None

            code, out, err, router = self.find("--save-dir", t.path, router=FakeRouter(answer=answer))
            self.assertEqual(code, 2)
            self.assertIn("ride-2.gpx appeared in", err)
            self.assertIn("nothing was saved", err)
            self.assertEqual(os.listdir(t.path), ["ride-2.gpx"])  # not even ride-1.gpx was written
            with open(os.path.join(t.path, "ride-2.gpx"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "someone else's")

    def test_a_file_that_appears_while_rides_are_written_is_not_overwritten(self):
        from route_planner import cli as cli_module

        real = cli_module.write_new_text
        with TempDir() as t:
            def racing(path, text):
                if path.endswith("ride-3.gpx"):
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write("someone else's")
                real(path, text)

            with mock.patch.object(cli_module, "write_new_text", racing):
                code, out, err, router = self.find("--save-dir", t.path)
            self.assertEqual(code, 2)
            self.assertIn("ride-3.gpx appeared in", err)
            self.assertEqual(os.listdir(t.path), ["ride-3.gpx"])  # rides 1 and 2 were removed again
            with open(os.path.join(t.path, "ride-3.gpx"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "someone else's")

    def test_a_ride_name_that_is_not_a_file_is_refused_before_anything_is_sent(self):
        for name in ("ride-1.gpx", "ride-9.gpx"):
            with self.subTest(name=name), TempDir() as t:
                os.mkdir(os.path.join(t.path, name))
                code, out, err, router = self.find("--save-dir", t.path, "--force")
                self.assertEqual(code, 2)
                self.assertIn(f"has {name}, which is not a file", err)
                self.assertEqual(router.urls, [])
                self.assertEqual(os.listdir(t.path), [name])

    def test_a_failed_search_removes_every_folder_it_created(self):
        def refuse(url):
            raise NetworkError("cannot reach example.invalid: no such host")

        with TempDir() as t:
            deep = os.path.join(t.path, "new", "sub", "rides")
            with mock.patch.object(search, "http_fetch", refuse):
                code, out, err = run_cli("find", "--near", f"{ORIGIN[0]},{ORIGIN[1]}", "--km", "20", "--save-dir", deep)
            self.assertEqual(code, 2)
            self.assertEqual(os.listdir(t.path), [])

    def test_settings_are_checked_before_anything_is_sent(self):
        with TempDir() as t:
            not_a_folder = t.write("file.txt", "x")
            new_folder = os.path.join(t.path, "new")
            for extra, msg in (
                (["--web-base", "ftp://x/"], "must start with http"),
                (["--pause", "1e300"], "pause between requests must be 0 to 60"),
                (["--pause", "61"], "pause between requests must be 0 to 60"),
                (["--save-dir", not_a_folder], "it is not a folder"),
                (["--save-dir", os.path.join(not_a_folder, "sub")], "cannot write to"),
                (["--profile", ""], "may only use letters"),
                (["--max-requests", "0"], "request limit must be"),
                (["--tolerance-pct", "500"], "tolerance must be"),
                (["--max-mtb-scale", "99"], "mtb:scale"),
                (["--model", os.path.join(t.path, "none.json")], "none.json"),
            ):
                for mode in ([], ["--dry-run"]):
                    if mode and extra[0] == "--save-dir":
                        continue  # a dry run saves nothing
                    with self.subTest(extra=extra, mode=mode):
                        code, out, err, router = self.find(*extra, *mode)
                        self.assertEqual(code, 2, out)
                        self.assertIn(msg, err)
                        self.assertNotIn("internal error", err)
                        self.assertEqual(router.urls, [])
            # a folder made for a search that then fails is not left behind
            def answer(url, n):
                raise NetworkError("cannot reach example.invalid: name not known")

            code, out, err, router = self.find("--save-dir", new_folder, router=FakeRouter(answer=answer))
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(new_folder))

    def test_flagged_stretches_in_json_are_capped(self):
        many = iter(range(10_000))

        def tags_for(quadrant):
            return {"highway": "path", "mtb:scale": "3"}

        # every other segment differs, so each is its own flagged stretch
        original = fake_brouter.FakeRouter.route_bytes

        def alternating(self, pts, profile="gravel"):
            data = json.loads(original(self, pts, profile))
            rows = data["features"][0]["properties"]["messages"]
            coords = data["features"][0]["geometry"]["coordinates"]
            header, new_rows = rows[0], []
            for i, c in enumerate(coords[1:], start=1):
                tag = "highway=path mtb:scale=3" if i % 2 else "highway=path mtb:scale=4"
                new_rows.append([str(int(round(c[0] * 1e6))), str(int(round(c[1] * 1e6))), "300", "100", "0", "0", "0", "0", "0", tag, "", "0", "0"])
            data["features"][0]["properties"]["messages"] = [header] + new_rows
            return json.dumps(data).encode("utf-8")

        with mock.patch.object(fake_brouter.FakeRouter, "route_bytes", alternating):
            code, out, err, router = self.find("--json", "--directions", "1")
        d = json.loads(out)
        self.assertEqual(code, 1)
        self.assertGreater(d["rides"][0]["flagged_count"], 100)
        self.assertEqual(len(d["rides"][0]["flagged"]), 20)

    def test_exit_code_1_when_no_ride_is_clear(self):
        hard = {k: dict(fake_brouter.TAGS["S"]) for k in fake_brouter.TAGS}
        with mock.patch.dict(fake_brouter.TAGS, hard):
            code, out, err, router = self.find()
        self.assertEqual(code, 1)
        self.assertNotIn(" none ", out)

    def test_dry_run_sends_nothing(self):
        def refuse(url):
            raise AssertionError("dry run used the network")

        with mock.patch.object(search, "http_fetch", refuse):
            code, out, err = run_cli("find", "--near", "-33.9,151.2", "--miles", "25", "--kind", "trail", "--dry-run")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Trail loops of about 25.0 mi", out)
        self.assertEqual(out.count("profile=mtb"), 8)

    def test_user_mistakes(self):
        for argv, msg in (
            (["--near", "91,0", "--miles", "20"], "invalid waypoint"),
            (["--near", "0.2,0.3", "--miles", "1"], "ride length must be"),
            (["--near", "0.2,0.3", "--miles", "20", "--top", "0"], "--top must be"),
            (["--near", "0.2,0.3", "--miles", "20", "--directions", "20"], "directions must be"),
            (["--near", "0.2,0.3", "--miles", "20", "--server-base", "file:///etc"], "must start with http"),
            (["--near", "0.2,0.3", "--miles", "20", "--profile", "../x"], "may only use letters"),
        ):
            with self.subTest(argv=argv):
                with mock.patch.object(search, "http_fetch", FakeRouter()):
                    code, out, err = run_cli("find", "--pause", "0", *argv)
                self.assertEqual(code, 2)
                self.assertIn(msg, err)
                self.assertNotIn("Traceback", err)

    def test_a_search_cut_short_says_so(self):
        def drops(url, n):
            if n >= 3:
                raise NetworkError("example.invalid did not answer within 60 seconds")
            return None

        code, out, err, router = self.find(router=FakeRouter(answer=drops))
        self.assertEqual(code, 1)  # rides were found, but the search is incomplete
        self.assertIn("Not listed: not tried: E, SE, S, SW, W, NW", out)
        self.assertIn("The search stopped early: example.invalid did not answer within 60 seconds", out)

    def test_server_messages_are_printed_safely(self):
        def answer(url, n):
            raise AnswerError("the server answered HTTP 500: \x1b[2J‮hidden")

        code, out, err, router = self.find(router=FakeRouter(answer=answer))
        self.assertEqual(code, 2)
        self.assertNotIn("\x1b", err)
        self.assertNotIn("‮", err)
        self.assertIn("no ride found", err)


if __name__ == "__main__":
    unittest.main()
