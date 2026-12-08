import math
from pathlib import Path
import sys

import pandas as pd

from runtime_code.r3_pooling import enough_information

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "automation/independent_r3"))
from apply_adjudication import compatible_ratio, reconcile


def test_wald_interval_fills_missing_point_without_inventing_sample_size():
    estimate = {"effect_type":"OR", "effect_size":None, "ci_lower":.81, "ci_upper":1.21,
                "ci_level":95, "total_n":None}
    assert compatible_ratio(estimate) is None
    estimate["evidence"] = {"ci_level":{"snippet":"95% profile-likelihood confidence interval"}}
    assert compatible_ratio(estimate) is None
    estimate["evidence"] = {"ci_level":{"snippet":"95% Wald confidence interval"}}
    assert compatible_ratio(estimate) > 0
    assert math.isclose(estimate["effect_size"], math.sqrt(.81 * 1.21))
    assert estimate["total_n"] is None


def test_reviewed_wald_estimate_can_pass_without_n():
    ratio = {"r3_wald_poolable":True, "Effect Type":"OR", "Effect Size":1.5, "Lower CI":1.2,
             "Upper CI":1.9, "SE":.12, "Sample Size":None}
    frame = pd.DataFrame([ratio, {**ratio, "r3_wald_poolable":False}, {**ratio, "Lower CI":0},
                         {**ratio, "Sample Size":3.2}, {"Sample Size":42}])
    assert enough_information(frame).tolist() == [True, False, False, False, True]


def test_human_queue_defaults_to_luna_and_resolved_haiku_is_used():
    a = {"decision":"INCLUDE", "reason":"Luna", "jbi":{"grade":"Good", "score_percent":90},
         "estimates":[{"primary":True, "effect_type":"RR", "effect_size":2, "ci_lower":1,
                       "ci_upper":4, "ci_level":95, "total_n":None}]}
    b = {**a, "decision":"EXCLUDE", "reason":"Haiku", "jbi":None, "estimates":[]}
    paired = {"context_id":"1|Tea|Bladder cancer", "pmid":"1", "luna":a, "haiku":b}
    in_review = reconcile(paired, [], [(2, "Eligibility", "Human review", {})])
    assert in_review["decision"] == "INCLUDE" and in_review["poolable"]
    assert in_review["human_review_rows"] == [2]
    reviewed = reconcile(paired, [(2, "Eligibility", "Haiku", {"Suggested fix":"Exclude this record."})], [])
    assert reviewed["decision"] == "EXCLUDE" and reviewed["estimates"] == []
