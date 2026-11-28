"""Tests for smoothing, gain and loss, grades and climbs."""

import unittest

from route_planner import elevation as el
from route_planner import synthetic
from route_planner.geo import cumulative_m


def profile(spec, step=20.0):
    """Build (dists, values) from [(length_m, grade), ...] pieces."""
    d, v = [0.0], [100.0]
    for length, grade in spec:
        n = int(round(length / step))
        for _ in range(n):
            d.append(d[-1] + step)
            v.append(v[-1] + grade * step)
    return d, v


class BasicsTest(unittest.TestCase):
    def test_fill_missing(self):
        cum = [0, 10, 20, 30, 40]
        self.assertEqual(el.fill_missing(cum, [None, 10.0, None, 30.0, None]), [10.0, 10.0, 20.0, 30.0, 30.0])
        self.assertIsNone(el.fill_missing(cum, [None, 5.0, None, None, None]))

    def test_resample(self):
        d, v = el.resample([0.0, 50.0], [0.0, 5.0], step=20.0)
        self.assertEqual(d, [0.0, 20.0, 40.0, 50.0])
        for got, want in zip(v, [0.0, 2.0, 4.0, 5.0]):
            self.assertAlmostEqual(got, want)

    def test_resample_with_repeated_points(self):
        d, v = el.resample([0.0, 0.0, 40.0], [1.0, 1.0, 5.0], step=20.0)
        self.assertEqual(d, [0.0, 20.0, 40.0])
        self.assertAlmostEqual(v[1], 3.0)

    def test_moving_average(self):
        self.assertEqual(el.moving_average([0, 3, 6, 9], 1), [1.5, 3.0, 6.0, 7.5])
        self.assertEqual(el.moving_average([1, 2], 0), [1, 2])


class GainLossTest(unittest.TestCase):
    def test_ramp_counts_in_full(self):
        self.assertEqual(el.gain_loss([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 3.0), (10.0, 0.0))

    def test_up_and_down(self):
        self.assertEqual(el.gain_loss([0, 10, 20, 15, 5, 12], 3.0), (27.0, 15.0))

    def test_wiggles_below_threshold_are_ignored(self):
        values = [100 + (2.0 if i % 2 else 0.0) for i in range(100)]
        self.assertEqual(el.gain_loss(values, 3.0), (0.0, 0.0))
        self.assertEqual(el.raw_gain_loss(values), (100.0, 98.0))

    def test_exact_threshold_counts(self):
        self.assertEqual(el.gain_loss([0, 3, 0], 3.0), (3.0, 3.0))

    def test_small_dip_before_the_first_climb_is_counted_from_its_low(self):
        values = [0, -1, -2, -2.9, -2, 0, 1, 3, 10, 50, 100]
        gain, loss = el.gain_loss(values, 3.0)
        self.assertAlmostEqual(gain, 102.9)
        self.assertAlmostEqual(loss, 2.9)
        # The mirror case: a small rise before the first descent.
        gain, loss = el.gain_loss([-v for v in values], 3.0)
        self.assertAlmostEqual(gain, 2.9)
        self.assertAlmostEqual(loss, 102.9)

    def test_empty_and_flat(self):
        self.assertEqual(el.gain_loss([], 3.0), (0.0, 0.0))
        self.assertEqual(el.gain_loss([5, 5, 5], 3.0), (0.0, 0.0))


class GradesAndClimbsTest(unittest.TestCase):
    def test_histogram_of_a_steady_grade(self):
        d, v = profile([(1000, 0.05)])
        hist = el.grade_histogram(d, v)
        bin_3_to_6 = [b for b in hist if b["low_pct"] == 3.0][0]
        self.assertAlmostEqual(bin_3_to_6["share"], 1.0)
        self.assertAlmostEqual(sum(b["distance_m"] for b in hist), 1000.0)

    def test_one_sustained_climb(self):
        d, v = profile([(1000, 0.0), (2000, 0.05), (1000, 0.0)])
        climbs = el.sustained_climbs(d, el.moving_average(v, 2))
        self.assertEqual(len(climbs), 1)
        c = climbs[0]
        self.assertAlmostEqual(c.length_m, 2000, delta=120)
        self.assertAlmostEqual(c.gain_m, 100, delta=2)
        self.assertAlmostEqual(c.start_m, 1000, delta=60)

    def test_short_break_is_merged_and_long_break_splits(self):
        d, v = profile([(1000, 0.05), (100, 0.0), (1000, 0.05)])
        self.assertEqual(len(el.sustained_climbs(d, v)), 1)
        d, v = profile([(1000, 0.05), (600, 0.0), (1000, 0.05)])
        self.assertEqual(len(el.sustained_climbs(d, v)), 2)

    def test_gentle_drag_is_not_a_climb(self):
        d, v = profile([(3000, 0.01)])
        self.assertEqual(el.sustained_climbs(d, v), [])

    def test_steepest(self):
        d, v = profile([(1000, 0.02), (400, 0.09), (1000, 0.02)])
        grade, at = el.steepest(d, v, 200.0)
        self.assertAlmostEqual(grade, 0.09)
        self.assertGreaterEqual(at, 1000)
        self.assertEqual(el.steepest([0.0, 20.0], [0.0, 1.0], 200.0), (None, None))


class SummaryTest(unittest.TestCase):
    def test_smoothing_recovers_the_true_climb_on_a_noisy_route(self):
        # The synthetic loop has +/- 1 m of noise on every elevation.
        r = synthetic.example_loop()
        cum = cumulative_m(r.latlons)
        true_gain, _ = el.raw_gain_loss(r.true_ele)
        s = el.summarize(cum, r.ele)
        self.assertLess(abs(s.gain_m - true_gain) / true_gain, 0.02)
        self.assertGreater(s.raw_gain_m / true_gain, 1.2)
        self.assertLess(abs(s.gain_m - s.loss_m), 5.0)  # a loop ends where it started

    def test_longest_climb_of_the_loop(self):
        r = synthetic.example_loop()
        cum = cumulative_m(r.latlons)
        s = el.summarize(cum, r.ele)
        total = cum[-1]
        # The main climb is built from 10% to 25% of the loop and rises 260 m.
        self.assertAlmostEqual(s.longest_climb.start_m / total, 0.10, delta=0.015)
        self.assertAlmostEqual(s.longest_climb.end_m / total, 0.25, delta=0.015)
        self.assertAlmostEqual(s.longest_climb.gain_m, 260, delta=10)

    def test_no_elevation(self):
        self.assertIsNone(el.summarize([0.0, 10.0], [None, None]))


if __name__ == "__main__":
    unittest.main()
