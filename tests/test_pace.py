"""Tests for the pace model: fit, leave-one-out error, CSV input, model files."""

import json
import math
import os
import unittest

from route_planner import pace, synthetic
from route_planner.geo import RouteError
from route_planner.pace import Ride, fit, format_minutes, load_model, load_rides, parse_duration, predict, save_model

from route_fixtures import EXAMPLES, TempDir

RIDES = [(10, 100), (20, 900), (15, 1500), (30, 300), (8, 1200), (25, 2500)]


def exact_rides(a=4.5, b=3.0):
    return [Ride(f"r{i}", mi, ft, a * mi + b * ft / 100) for i, (mi, ft) in enumerate(RIDES)]


class FitTest(unittest.TestCase):
    def test_recovers_exact_coefficients(self):
        m = fit(exact_rides())
        self.assertAlmostEqual(m.a_min_per_mile, 4.5, places=9)
        self.assertAlmostEqual(m.b_min_per_100ft, 3.0, places=9)
        self.assertAlmostEqual(m.rmse_min, 0.0, places=9)
        self.assertEqual(m.warnings, [])

    def test_leave_one_out_matches_refitting(self):
        rides = exact_rides()
        noise = [3.0, -2.0, 4.0, -5.0, 1.0, -1.5]
        rides = [Ride(r.name, r.miles, r.climb_ft, r.minutes + e) for r, e in zip(rides, noise)]
        m = fit(rides)
        for i, res in enumerate(m.residuals):
            others = fit(rides[:i] + rides[i + 1 :])
            want = rides[i].minutes - others.predict_minutes(rides[i].miles, rides[i].climb_ft)
            self.assertAlmostEqual(res["loo_residual"], want, places=6)
        self.assertGreater(m.loo_rmse_min, m.rmse_min)
        self.assertIsNotNone(m.se_a)

    def test_example_rides_recover_the_generating_model(self):
        m = fit(load_rides(os.path.join(EXAMPLES, "reference-rides.csv")))
        self.assertEqual(m.n_rides, 12)
        self.assertLess(abs(m.a_min_per_mile - synthetic.TRUE_A), 3 * m.se_a)
        self.assertLess(abs(m.b_min_per_100ft - synthetic.TRUE_B), 3 * m.se_b)
        self.assertLess(m.loo_rms_pct, 6.0)

    def test_refuses_fits_it_cannot_make(self):
        with self.assertRaises(RouteError):
            fit(exact_rides()[:2])
        with self.assertRaises(RouteError) as cm:
            fit([Ride("f", mi, 0, 4 * mi) for mi in (5, 10, 20)])
        self.assertIn("climbing", str(cm.exception))
        with self.assertRaises(RouteError) as cm:
            fit([Ride("same", mi, 50 * mi, 5 * mi) for mi in (5, 10, 20)])
        self.assertIn("same feet climbed per mile", str(cm.exception))

    def test_numbers_too_large_to_fit_are_refused_not_turned_into_nan(self):
        # Before this check these gave NaN coefficients and residuals with no error.
        # The first overflows the sums, the second only the squared residuals.
        others = [Ride("b", 10, 1000, 60), Ride("c", 20, 200, 110), Ride("d", 15, 1500, 100)]
        cases = (
            [Ride("a", 1e160, 100, 1e161)] + others,
            [Ride("a", 10, 100, 1e200)] + others,
        )
        for rides in cases:
            with self.subTest(rides=rides[0]):
                with self.assertRaises(RouteError) as cm:
                    fit(rides)
                self.assertIn("too large to fit", str(cm.exception))

    def test_warns_about_a_negative_climbing_term(self):
        rides = [Ride("a", 10, 100, 60), Ride("b", 10, 1000, 50), Ride("c", 20, 200, 110)]
        m = fit(rides)
        self.assertLess(m.b_min_per_100ft, 0)
        self.assertTrue(any("negative" in w for w in m.warnings))
        self.assertTrue(any("only 3" in w for w in m.warnings))


class PredictTest(unittest.TestCase):
    def test_prediction_and_band(self):
        m = fit(exact_rides())
        p = predict(m, 20, 1000)
        self.assertAlmostEqual(p.minutes, 4.5 * 20 + 3.0 * 10)
        self.assertAlmostEqual(p.low_minutes, p.minutes)  # no error on exact data
        self.assertEqual(p.warnings, [])

    def test_extrapolation_warnings(self):
        m = fit(exact_rides())
        p = predict(m, 80, 100)
        self.assertEqual(len(p.warnings), 2)
        self.assertIn("80.0 mi", p.warnings[0])


class CsvTest(unittest.TestCase):
    def test_reads_metric_columns_and_durations(self):
        text = "# my rides\nride,km,climb_m,moving_time\nOne,16.09344,30.48,1:05:30\n\nTwo,32.18688,0,0:50:00\n"
        with TempDir() as t:
            rides = load_rides(t.write("r.csv", text))
        self.assertEqual(len(rides), 2)
        self.assertAlmostEqual(rides[0].miles, 10.0)
        self.assertAlmostEqual(rides[0].climb_ft, 100.0)
        self.assertAlmostEqual(rides[0].minutes, 65.5)
        self.assertAlmostEqual(rides[1].minutes, 50.0)

    def test_missing_name_gets_a_label(self):
        with TempDir() as t:
            rides = load_rides(t.write("r.csv", "miles,climb_ft,minutes\n10,100,50\n"))
        self.assertEqual(rides[0].name, "ride 1")

    def test_errors_name_the_problem(self):
        cases = {
            "miles,minutes\n10,50\n": "climb_ft or climb_m",
            "name,miles,climb_ft,minutes\nA,10,abc,50\n": "data row 1 (A)",
            "name,miles,climb_ft,minutes\nA,10,100,50\nB,-3,100,50\n": "data row 2 (B)",
            "# only a comment\n": "no rides",
            "name,miles,climb_ft,minutes\n": "no rides",
            "miles,climb_ft,moving_time\n10,100,1:00:75\n": "non-numeric",
            # 45:30 could be 45 h 30 min or 45 min 30 s, so it is refused rather than guessed.
            "miles,climb_ft,moving_time\n10,100,45:30\n": "hours:minutes or minutes:seconds",
            # A decimal comma must not turn 12,5 km into 125 km.
            "km,climb_m,minutes\n\"12,5\",100,50\n": "non-numeric",
            # 10 miles in 50 hours (minutes typed as hours) is not a bike ride.
            "miles,climb_ft,moving_time\n10,100,50:00:00\n": "check the units",
            "miles,climb_ft,minutes\n200,100,60\n": "200.0 mi in 1 h 00 min is 200.0 mph",
            # Absurd climbing (a typo or a unit mix-up) would overflow the fit.
            "name,miles,climb_ft,minutes\nA,10,1e308,50\n": "data row 1 (A): 1e+308 ft of climbing in 10.0 mi",
            "name,miles,climb_ft,minutes\nA,10,25000,50\n": "more than 2,000 ft per mile",
            "a,b\n\"unclosed\n": "missing column",
        }
        with TempDir() as t:
            for text, message in cases.items():
                with self.assertRaises(RouteError) as cm:
                    load_rides(t.write("r.csv", text))
                self.assertIn(message, str(cm.exception))
        with self.assertRaises(RouteError):
            load_rides(os.path.join(EXAMPLES, "missing.csv"))

    def test_parse_duration(self):
        self.assertEqual(parse_duration("2:03:00"), 123.0)
        self.assertEqual(parse_duration("0:45:30"), 45.5)
        with self.assertRaises(pace.AmbiguousDuration):
            parse_duration("0:45")
        for bad in ("45", "1:60:00", "1:00:60", "a:10:00", "1:2:3:4", ""):
            with self.assertRaises(ValueError):
                parse_duration(bad)

    def test_thousands_separators_are_read(self):
        with TempDir() as t:
            rides = load_rides(t.write("r.csv", 'miles,climb_ft,minutes\n20,"1,450",120\n'))
        self.assertEqual(rides[0].climb_ft, 1450.0)

    def test_files_that_are_not_utf8_csv(self):
        with TempDir() as t:
            latin = os.path.join(t.path, "rides-latin1.csv")
            with open(latin, "wb") as fh:
                fh.write("name,miles,climb_ft,minutes\nCaf\u00e9 loop,10,100,50\n".encode("cp1252"))
            with self.assertRaises(RouteError) as cm:
                load_rides(latin)
            self.assertIn("not a UTF-8 text CSV", str(cm.exception))
            # A binary ride recording (the header of a .fit file has NUL bytes).
            fit_file = os.path.join(t.path, "ride.fit")
            with open(fit_file, "wb") as fh:
                fh.write(b"\x0e\x10\xd9\x07\x00\x00\x00\x00.FIT\x00\x00" + bytes(range(256)))
            with self.assertRaises(RouteError) as cm:
                load_rides(fit_file)
            self.assertIn("binary", str(cm.exception))


class ModelFileTest(unittest.TestCase):
    def test_round_trip_leaves_no_temp_files(self):
        m = fit(exact_rides())
        with TempDir() as t:
            path = os.path.join(t.path, "model.json")
            save_model(m, path)
            self.assertEqual(os.listdir(t.path), ["model.json"])
            back = load_model(path)
        self.assertAlmostEqual(back.a_min_per_mile, m.a_min_per_mile)
        self.assertEqual(back.miles_range, m.miles_range)

    def test_non_finite_values_inside_residuals_are_saved_as_null(self):
        m = fit(exact_rides())
        m.residuals[0]["residual"] = math.nan
        m.residuals[1]["loo_residual"] = math.inf
        d = m.to_json()
        self.assertIsNone(d["residuals"][0]["residual"])
        self.assertIsNone(d["residuals"][1]["loo_residual"])
        with TempDir() as t:
            path = os.path.join(t.path, "model.json")
            save_model(m, path)  # allow_nan=False would raise if any NaN were left
            with open(path) as fh:
                self.assertIsNone(json.load(fh)["residuals"][0]["residual"])

    def test_undefined_leave_one_out_is_saved_as_null(self):
        m = fit(exact_rides())
        m.loo_rms_pct = math.nan
        with TempDir() as t:
            path = os.path.join(t.path, "model.json")
            save_model(m, path)
            with open(path) as fh:
                self.assertIsNone(json.load(fh)["loo_rms_pct"])
            self.assertTrue(math.isnan(load_model(path).loo_rms_pct))

    def test_bad_model_files(self):
        with TempDir() as t:
            for text in ("not json", "{}", '{"version": 1}', '{"version": 1, "a_min_per_mile": "x"}', "[" * 100000,
                         '{"version": 1, "n_rides": ' + "9" * 800_000 + "}"):
                with self.assertRaises(RouteError):
                    load_model(t.write("m.json", text))
            with self.assertRaises(RouteError):
                save_model(fit(exact_rides()), os.path.join(t.path, "no-such-folder", "m.json"))

    def test_non_finite_or_impossible_values_are_refused(self):
        good = fit(exact_rides()).to_json()
        cases = [
            ("a_min_per_mile", "NaN"),
            ("a_min_per_mile", "Infinity"),
            ("b_min_per_100ft", "-Infinity"),
            ("loo_rms_pct", "NaN"),
            ("loo_rms_pct", "-5"),
            ("rmse_min", "1e999"),
            ("miles_range", "[30, 10]"),
            ("n_rides", "2"),
        ]
        with TempDir() as t:
            for key, literal in cases:
                with self.subTest(key=key, value=literal):
                    text = json.dumps(dict(good, **{key: "@"})).replace('"@"', literal)
                    with self.assertRaises(RouteError) as cm:
                        load_model(t.write("m.json", text))
                    self.assertTrue("damaged" in str(cm.exception) or "not valid JSON" in str(cm.exception))

    def test_error_band_never_goes_below_zero(self):
        m = fit(exact_rides())
        m.loo_rms_pct = 250.0
        p = predict(m, 20, 1000)
        self.assertEqual(p.low_minutes, 0.0)
        self.assertAlmostEqual(p.high_minutes, 3.5 * p.minutes)
        self.assertTrue(any("too rough" in w for w in p.warnings))

    def test_a_very_rough_fit_warns(self):
        rides = [Ride("a", 10, 100, 40), Ride("b", 10, 1000, 200), Ride("c", 20, 200, 60),
                 Ride("d", 30, 500, 400), Ride("e", 15, 1500, 70), Ride("f", 25, 300, 90)]
        m = fit(rides)
        self.assertGreater(m.loo_rms_pct, pace.ROUGH_MODEL_PCT)
        self.assertTrue(any("too rough" in w for w in m.warnings))

    def test_format_minutes(self):
        self.assertEqual(format_minutes(95.4), "1 h 35 min")
        self.assertEqual(format_minutes(59.6), "1 h 00 min")
        self.assertEqual(format_minutes(42), "42 min")
        self.assertEqual(format_minutes(-179), "-2 h 59 min")
        self.assertEqual(format_minutes(-0.2), "0 min")
        with self.assertRaises(ValueError):
            format_minutes(math.nan)

    def test_json_has_the_formula(self):
        d = fit(exact_rides()).to_json()
        self.assertEqual(d["version"], pace.MODEL_VERSION)
        self.assertIn("feet climbed / 100", d["model"])


if __name__ == "__main__":
    unittest.main()
