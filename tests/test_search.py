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
import unittest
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
                   {"max_requests": 41}, {"tolerance": 0.0}, {"directions": 0}):
            with self.subTest(kw=kw), self.assertRaises(RouteError):
                run(FakeRouter(), **kw)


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
        status, headers, body = server.reply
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
        self.server.paths, self.server.agents = [], []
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
        self.server.reply = (302, {"Location": "http://example.invalid/elsewhere"}, b"")
        with self.assertRaisesRegex(NetworkError, "redirected"):
            http_fetch(self.base)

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
        with mock.patch.object(search, "http_fetch", router):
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
        self.assertIn("nothing else left this computer", out)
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
        self.assertEqual(code, 0)
        self.assertIn("not tried, the server stopped answering: E, SE, S, SW, W, NW", out)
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
