"""Tests for the command-line interface, including the recorded example output."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

from route_planner import cli, synthetic
from route_planner.cli import main

from route_fixtures import EXAMPLES, REPO, TempDir, gpx_text


def run_cli(*argv, cwd=REPO):
    """Run the CLI in-process; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    os.chdir(cwd)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exc:  # argparse --help and usage errors
                code = exc.code
    finally:
        os.chdir(old)
    return code, out.getvalue(), err.getvalue()


def recorded_runs():
    """(command words, expected stdout, expected exit code) from examples/output.txt."""
    with open(os.path.join(EXAMPLES, "output.txt"), encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    runs, i = [], 0
    while i < len(lines):
        if lines[i].startswith("$ python3 -m route_planner "):
            words = lines[i][len("$ python3 -m route_planner ") :].split()
            body = []
            i += 1
            while not re.match(r"^\[exit code \d+\]$", lines[i]):
                body.append(lines[i])
                i += 1
            code = int(lines[i][len("[exit code ") : -1])
            runs.append((words, "\n".join(body) + "\n", code))
        i += 1
    return runs


class RecordedOutputTest(unittest.TestCase):
    def test_examples_output_is_current(self):
        runs = recorded_runs()
        self.assertGreaterEqual(len(runs), 8)
        for words, expected, code in runs:
            with self.subTest(command=" ".join(words)):
                got_code, got, err = run_cli(*words)
                self.assertEqual(err, "")
                self.assertEqual(got, expected)
                self.assertEqual(got_code, code)

    def test_demo_files_match_the_examples(self):
        with TempDir() as t:
            code, out, _ = run_cli("demo-files", t.path)
            self.assertEqual(code, 0)
            self.assertIn("synthetic", out)
            for name in synthetic.EXAMPLE_FILES:
                with open(os.path.join(t.path, name), "rb") as a, open(os.path.join(EXAMPLES, name), "rb") as b:
                    self.assertEqual(a.read(), b.read(), name)

    def test_demo_files_never_overwrites_without_force(self):
        with TempDir() as t:
            mine = t.write("reference-rides.csv", "name,miles,climb_ft,minutes\nMine,10,100,50\n")
            code, out, err = run_cli("demo-files", t.path)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("already has reference-rides.csv", err)
            self.assertIn("--force", err)
            with open(mine, encoding="utf-8") as fh:
                self.assertIn("Mine", fh.read())
            self.assertEqual(os.listdir(t.path), ["reference-rides.csv"])  # nothing else written either
            code, _, _ = run_cli("demo-files", t.path, "--force")
            self.assertEqual(code, 0)
            with open(mine, encoding="utf-8") as fh:
                self.assertTrue(fh.read().startswith("# Invented reference rides"))

    def test_demo_images_are_current(self):
        # The charts in docs/images are drawn from the example files; a change
        # to the examples or the package must be followed by redrawing them.
        p = subprocess.run(
            [sys.executable, os.path.join("docs", "make_demo_images.py"), "--check"],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(p.returncode, 0, p.stderr)


class JsonTest(unittest.TestCase):
    def json_of(self, *argv):
        code, out, err = run_cli(*argv, "--json")
        self.assertEqual(err, "")
        return code, json.loads(out)

    def test_analyze(self):
        code, d = self.json_of("analyze", "examples/example-loop.gpx")
        self.assertEqual(code, 0)
        self.assertEqual(d["shape"]["kind"], "loop")
        self.assertGreater(d["elevation"]["raw_gain_m"], d["elevation"]["gain_m"])
        self.assertEqual(len(d["elevation"]["grade_histogram"]), 9)

    def test_screen_compare_and_report(self):
        code, d = self.json_of("screen", "examples/example-loop.gpx")
        self.assertEqual((code, len(d["flagged"])), (1, 1))
        code, d = self.json_of("compare", "examples/example-loop.gpx", "examples/example-loop-routed.geojson")
        self.assertEqual((code, d["ok"], len(d["skipped"])), (1, False, 1))
        self.assertEqual(len(d["skipped"][0]["plan_flags_inside"]), 1)
        code, d = self.json_of("report", "examples/example-out-and-back.gpx", "--rides", "examples/reference-rides.csv")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(d), ["analyze", "predict", "screen"])

    def test_fit_predict_and_link(self):
        code, d = self.json_of("fit", "examples/reference-rides.csv")
        self.assertEqual((code, d["n_rides"]), (0, 12))
        code, d = self.json_of("predict", "examples/example-out-and-back.gpx", "--rides", "examples/reference-rides.csv")
        self.assertAlmostEqual(d["minutes"], d["a_min_per_mile"] * d["miles"] + d["b_min_per_100ft"] * d["climb_ft"] / 100)
        code, d = self.json_of("link", "--point", "0.2,0.3", "--point", "0.21,0.31")
        self.assertEqual(d["waypoints"], [[0.2, 0.3], [0.21, 0.31]])
        self.assertIn("format=geojson", d["brouter_server_geojson"])


class CommandTest(unittest.TestCase):
    def test_fit_save_then_predict_with_the_model(self):
        with TempDir() as t:
            model = os.path.join(t.path, "model.json")
            code, out, _ = run_cli("fit", "examples/reference-rides.csv", "--save", model)
            self.assertEqual(code, 0)
            self.assertIn("saved to", out)
            a = run_cli("predict", "examples/example-loop.gpx", "--model", model)
            b = run_cli("predict", "examples/example-loop.gpx", "--rides", "examples/reference-rides.csv")
        self.assertEqual(a, b)

    def test_report_exit_codes(self):
        code, out, _ = run_cli("report", "examples/example-loop.gpx")
        self.assertEqual(code, 1)
        self.assertNotIn("Predicted", out)
        self.assertEqual(run_cli("report", "examples/example-out-and-back.gpx")[0], 0)

    def test_limits_flags(self):
        code, out, _ = run_cli("screen", "examples/example-loop.gpx", "--max-mtb-scale", "2", "--worst-smoothness", "very_bad")
        self.assertEqual(code, 0)
        self.assertIn("none above your limits", out)

    def test_untagged_route_is_not_reported_as_fine(self):
        with TempDir() as t:
            path = t.write("plain.gpx", gpx_text([(0.2, 0.3, "1", None), (0.21, 0.3, "2", None)]))
            code, out, _ = run_cli("screen", path)
            self.assertEqual(code, 1)
            self.assertIn("could not be screened", out)
            self.assertEqual(run_cli("report", path)[0], 1)

    def test_mostly_untagged_route_needs_attention(self):
        pts = [(0.2 + 0.001 * i, 0.3, "1", "highway=track surface=gravel" if i == 0 else None) for i in range(2)]
        pts += [(0.202, 0.3, "1", "")] + [(0.202 + 0.001 * i, 0.3, "1", None) for i in range(1, 4)]
        with TempDir() as t:
            path = t.write("sparse.gpx", gpx_text(pts))
            code, out, _ = run_cli("screen", path)
            d = json.loads(run_cli("screen", path, "--json")[1])
        self.assertEqual(code, 1)
        self.assertIn("60% of the route has no way tags", out)
        self.assertEqual((d["flagged"], d["mostly_unscreened"]), ([], True))

    def test_control_characters_from_files_are_not_printed(self):
        # XML forbids these characters, but JSON strings may carry them.
        name = "Evil\x1b[31m red\x1b]0;title\x07 loop\u202e\u200b\u200f\u061c\u2028\u2029"
        doc = {
            "type": "Feature",
            "properties": {"name": name},
            "geometry": {"type": "LineString", "coordinates": [[0.3, 0.2, 1], [0.3, 0.21, 2]]},
        }
        with TempDir() as t:
            path = t.write("ansi.geojson", json.dumps(doc))
            code, out, _ = run_cli("analyze", path)
            _, js, _ = run_cli("analyze", path, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], "Evil[31m red]0;title loop")
        self.assertNotRegex(out, "[\x00-\x08\x0b-\x1f\x7f\u200b\u200f\u061c\u2028\u2029]")
        self.assertEqual(json.loads(js)["name"], name)  # JSON escapes them, so it keeps them

    def test_an_unpaired_surrogate_in_a_file_is_not_an_internal_error(self):
        # JSON may carry half of a surrogate pair, which cannot be written to a terminal at all.
        text = (
            '{"type": "Feature", "properties": {"name": "Half \\ud800 pair", "messages": ['
            '["Longitude", "Latitude", "Elevation", "Distance", "WayTags"],'
            '["300000", "210000", "2", "1100", "highway=path mtb:scale=4\\udfff"]]},'
            '"geometry": {"type": "LineString", "coordinates": [[0.3, 0.2, 1], [0.3, 0.21, 2]]}}'
        )
        with TempDir() as t:
            path = t.write("surrogate.geojson", text)
            for cmd in ("analyze", "screen"):
                with self.subTest(cmd=cmd):
                    out, err = io.StringIO(), io.StringIO()
                    # a strict UTF-8 stream, as a real terminal or pipe is
                    strict = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
                    with contextlib.redirect_stdout(strict), contextlib.redirect_stderr(err):
                        code = main([cmd, path])
                        strict.flush()
                    self.assertIn(code, (0, 1))
                    self.assertNotIn("internal error", err.getvalue())
                    self.assertIn(b"Half  pair", strict.buffer.getvalue())

    def test_a_huge_value_quoted_in_an_error_is_cut(self):
        doc = '{"type": "Feature", "geometry": {"type": "LineString", "coordinates": [["' + "9" * 200_000 + '", 0], [0, 0]]}}'
        with TempDir() as t:
            code, out, err = run_cli("analyze", t.write("huge.geojson", doc))
        self.assertEqual(code, 2)
        self.assertLess(len(err), 2200)
        self.assertTrue(err.rstrip().endswith("..."))

    def test_negative_coordinates_and_conflicting_link_options(self):
        code, out, err = run_cli("link", "--point", "-33.90,151.20", "--point", "-33.91,-151.21", "--json")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["waypoints"], [[-33.9, 151.2], [-33.91, -151.21]])
        for extra, message in (
            (["--point", "0.2,0.3", "--point", "0.21,0.31", "--count", "3"], "do nothing with --point"),
            (["examples/example-loop.gpx", "--count", "3", "--every-mi", "2"], "not both"),
        ):
            code, _, err = run_cli("link", *extra)
            self.assertEqual(code, 2)
            self.assertIn(message, err)

    def test_fit_will_not_overwrite_the_rides_file(self):
        with TempDir() as t:
            with open(os.path.join(EXAMPLES, "reference-rides.csv"), encoding="utf-8") as fh:
                rides = t.write("my-rides.csv", fh.read())
            code, _, err = run_cli("fit", rides, "--save", rides)
            with open(rides, encoding="utf-8") as fh:
                self.assertTrue(fh.read().startswith("#"))
        self.assertEqual(code, 2)
        self.assertIn("would overwrite the rides file", err)

    def test_compare_identical_files_is_ok(self):
        code, out, _ = run_cli("compare", "examples/example-out-and-back.gpx", "examples/example-out-and-back.gpx")
        self.assertEqual(code, 0)
        self.assertIn("Verdict: OK", out)

    def test_help_for_every_command(self):
        for cmd in ("analyze", "screen", "fit", "predict", "compare", "link", "report", "find", "demo-files"):
            code, out, _ = run_cli(cmd, "--help")
            self.assertEqual(code, 0, cmd)
            self.assertIn("usage:", out)


class ErrorTest(unittest.TestCase):
    def assert_clean_error(self, argv, message):
        code, out, err = run_cli(*argv)
        self.assertEqual(code, 2, argv)
        self.assertNotIn("Traceback", err)
        self.assertIn(message, err)

    def test_user_mistakes_give_short_errors(self):
        self.assert_clean_error(["analyze", "examples/nope.gpx"], "error: cannot read")
        self.assert_clean_error(["fit", "examples/example-loop.gpx"], "error:")
        self.assert_clean_error(["predict", "examples/example-loop.gpx"], "--rides")
        self.assert_clean_error(["link"], "error: give a route file")
        self.assert_clean_error(["link", "examples/example-loop.gpx", "--point", "0.2,0.3"], "not both")
        self.assert_clean_error(["link", "examples/example-loop.gpx", "--count", "1"], "at least 2")
        self.assert_clean_error(["link", "examples/example-loop.gpx", "--every-mi", "0.05"], "waypoints is more than")
        self.assert_clean_error(["compare", "a.gpx", "b.gpx", "--threshold-m", "-5"], "positive")
        self.assert_clean_error(["screen", "examples/example-loop.gpx", "--max-mtb-scale", "9"], "between 0 and 6")
        self.assert_clean_error(["demo-files", os.path.join(EXAMPLES, "output.txt", "x")], "cannot write")

    def test_bad_files_give_short_errors(self):
        with TempDir() as t:
            latin = os.path.join(t.path, "rides-latin1.csv")
            with open(latin, "wb") as fh:
                fh.write("name,miles,climb_ft,minutes\nCaf\u00e9,10,100,50\n".encode("cp1252"))
            self.assert_clean_error(["fit", latin], "not a UTF-8 text CSV")
            model = t.write("nan.json", '{"version": 1, "a_min_per_mile": NaN}')
            self.assert_clean_error(["predict", "examples/example-loop.gpx", "--model", model], "not valid JSON")
            glitch = [(0.2 + 0.001 * i, 0.3, "1", None) for i in range(3)] + [(9.2, 0.3, "1", None)]
            path = t.write("glitch.gpx", gpx_text(glitch))
            self.assert_clean_error(["compare", "examples/example-loop.gpx", path], "GPS glitch")
            self.assert_clean_error(["analyze", t.path], "not a regular file")

    def test_absurd_numbers_in_files_are_input_errors_not_internal_errors(self):
        huge = int("9" * 400)
        coords = [[0.3, 0.2, 10], [0.3, 0.201, 11], [0.3, 0.202, 12]]
        doc = {
            "type": "Feature",
            "properties": {"messages": [["Longitude", "Latitude", "Distance", "WayTags"], [300000, huge, huge, "a=b"]]},
            "geometry": {"type": "LineString", "coordinates": coords},
        }
        with TempDir() as t:
            path = t.write("huge.geojson", json.dumps(doc))
            self.assert_clean_error(["screen", path], "non-numeric Distance")
            rides = t.write("rides.csv", "name,miles,climb_ft,minutes\nA,10,1e308,50\nB,20,200,100\nC,15,900,90\n")
            model = os.path.join(t.path, "model.json")
            for argv in (["fit", rides], ["fit", rides, "--save", model],
                         ["predict", "examples/example-loop.gpx", "--rides", rides]):
                with self.subTest(argv=argv[:2]):
                    self.assert_clean_error(argv, "ft per mile")
                    code, out, err = run_cli(*argv)
                    self.assertNotIn("internal error", err)
                    self.assertNotIn("nan", out.lower())
            self.assertFalse(os.path.exists(model))

    def test_internal_errors_are_one_line_and_never_exit_1(self):
        with mock.patch.object(cli, "analyze_data", side_effect=ZeroDivisionError("float division by zero")):
            self.assert_clean_error(["analyze", "examples/example-loop.gpx"], "internal error (ZeroDivisionError")

    def test_predict_needs_elevation(self):
        with TempDir() as t:
            path = t.write("flat.gpx", gpx_text([(0.2, 0.3, None, None), (0.21, 0.3, None, None)]))
            self.assert_clean_error(["predict", path, "--rides", "examples/reference-rides.csv"], "no elevation")
            code, out, _ = run_cli("analyze", path)
        self.assertEqual(code, 0)
        self.assertIn("none in this file", out)

    def test_no_command_prints_help(self):
        code, out, _ = run_cli()
        self.assertEqual(code, 2)
        self.assertIn("usage:", out)

    def test_a_terminal_that_is_not_utf8_gets_escapes_not_an_error(self):
        with TempDir() as t:
            path = t.write("named.gpx", gpx_text([(0.0, 0.0, "100", None), (0.0, 0.01, "110", None)], name="Stra\u00dfe \u2192 Weg"))
            p = subprocess.run(
                [sys.executable, "-m", "route_planner", "analyze", path],
                cwd=REPO, capture_output=True, text=True, timeout=60,
                env={**os.environ, "PYTHONIOENCODING": "ascii"},
            )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Stra\\xdfe \\u2192 Weg", p.stdout)

    def test_module_entry_point(self):
        p = subprocess.run(
            [sys.executable, "-m", "route_planner", "--version"],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(p.returncode, 0)
        self.assertRegex(p.stdout, r"route_planner \d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
