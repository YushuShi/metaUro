from copy import deepcopy
import math
import unittest

from quantitative_completion import complete_estimate


def source(text="", location="Table 2, exposed row"):
    return {"component": "article", "location": location, "snippet": text}


class QuantitativeCompletionTests(unittest.TestCase):
    def setUp(self):
        self.estimate = {"effect_type": "RR", "effect_size": 1.5, "ci_lower": None,
                         "ci_upper": None, "ci_level": None, "p_value": ".03", "total_n": None,
                         "evidence": {"effect_size": source("RR 1.5"), "p_value": source("P = .03")}}

    def test_p_and_effect_round_trip_without_sample_size(self):
        original = deepcopy(self.estimate)
        completed = complete_estimate("1", self.estimate)
        self.assertIn("ci_from_p", completed["quantitative_completion"])
        self.assertEqual(completed["ci_level"], 95)
        self.assertIsNone(completed["total_n"])
        self.assertEqual(self.estimate, original)
        self.assertEqual(complete_estimate("1", completed), completed)
        interval = {key: completed[key] for key in ("ci_lower", "ci_upper", "ci_level")}
        reported = {**original, **interval, "total_n": 555, "p_value": None}
        reported["evidence"].update(ci_lower=source(), ci_upper=source(), ci_level=source("95% CI"))
        result = complete_estimate("1", reported)
        self.assertTrue(math.isclose(result["p_value"], .03))
        self.assertEqual(result["total_n"], 555)
        self.assertEqual({key: result[key] for key in interval}, interval)

    def test_trend_or_global_p_never_supplies_interval(self):
        for label in ("P for trend", "Ptrend", "global test", "p-value (global)", "joint test", "log-rank test"):
            with self.subTest(label=label):
                self.estimate["evidence"]["p_value"] = source("P = .03", f"Table 2, {label} column")
                result = complete_estimate("1", self.estimate)
                self.assertIsNone(result["p_value"])
                self.assertIsNone(result["ci_lower"])
                self.assertEqual(result["quantitative_completion"]["excluded_reported_p"]["value"], ".03")

    def test_reported_bound_and_non_wald_result(self):
        self.estimate["p_value"] = "<.03"
        self.estimate["evidence"]["p_value"] = source("P < .03")
        self.assertEqual(complete_estimate("1", self.estimate), self.estimate)
        self.estimate["p_value"] = ".03"
        self.estimate["evidence"]["p_value"] = source("P = .03, Fisher's exact test")
        self.assertEqual(complete_estimate("1", self.estimate), self.estimate)

    def test_missing_level_and_asymmetric_or_non_wald_ci(self):
        self.estimate.update(p_value=None, ci_lower=1.1, ci_upper=2.05)
        self.estimate["evidence"].update(ci_lower=source(), ci_upper=source())
        self.assertIsNone(complete_estimate("1", self.estimate)["p_value"])
        self.estimate.update(ci_level=95, ci_lower=1.49)
        self.assertIsNone(complete_estimate("1", self.estimate)["p_value"])
        self.estimate.update(ci_lower=1.1)
        self.estimate["evidence"]["ci_upper"] = source("95% profile likelihood CI")
        self.assertIsNone(complete_estimate("1", self.estimate)["p_value"])

    def test_trend_p_replaced_by_approximation_from_reported_ci(self):
        self.estimate.update(ci_lower=1.1, ci_upper=2.05, ci_level=95)
        self.estimate["evidence"].update(ci_lower=source(), ci_upper=source(),
                                         p_value=source("P for trend = .03"))
        result = complete_estimate("1", self.estimate)
        self.assertIsNotNone(result["p_value"])
        self.assertEqual(set(result["quantitative_completion"]), {"excluded_reported_p", "p_from_ci"})
        self.assertEqual(result["ci_lower"], 1.1)
        self.assertEqual(result["ci_upper"], 2.05)

    def test_declared_single_cox_p_kept_when_excerpt_mentions_interaction(self):
        self.estimate["evidence"]["p_value"] = source("First value Cox P; second value interaction P, not used.")
        result = complete_estimate("1", self.estimate)
        self.assertEqual(result["p_value"], ".03")


if __name__ == "__main__":
    unittest.main()
