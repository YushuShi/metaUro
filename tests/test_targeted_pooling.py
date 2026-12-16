"""Regression tests for the December 15 review of existing estimates."""
from copy import deepcopy
import math

import unittest

from automation.independent_r3 import targeted_pooling as tp
from runtime_code.r3_pooling import sample_size_eligible


def _cached(d):
    row = {
        "context_id": d.context, "Effect ID": d.effect_id, "PMID": d.pmid,
        "Effect Type": d.measure, "Effect Size": d.estimate, "Lower CI": d.lower, "Upper CI": d.upper,
        "SE": math.log(d.upper / d.lower) / 3.92, "Sample Size": d.n, "Quality Score": d.grade,
        "final_status": "ELIGIBLE_NOT_POOLABLE", "Primary Estimate": False, "policy_poolable": False,
        "subexposure_pooling_selected": False, "display_only": True,
    }
    if d.pmid == "26047130":
        row.update(human_adjudication={"review_id": "metaVir-0331", "follow_up_required": True},
                   human_review_follow_up=["Verify 150 versus 152"], manual_poolable=False)
    return row


class TargetedPoolingTests(unittest.TestCase):
    def test_existing_estimate_selected_without_changing_evidence(self):
        for entries in tp.DECISIONS.values():
            for d in entries:
                with self.subTest(pmid=d.pmid):
                    row = _cached(d)
                    before = deepcopy(row)
                    tp._accept(row, d, "test")
                    for field in ("context_id", "Effect ID", "Effect Size", "Lower CI", "Upper CI", "SE",
                                  "Sample Size", "Quality Score", "human_adjudication", "human_review_follow_up"):
                        assert row.get(field) == before.get(field)
                    assert all(row[k] for k in ("Primary Estimate", "policy_poolable", "subexposure_pooling_selected"))
                    assert row["final_status"] == "INCLUDE_META"
                    assert row["reviewed_pooling_resolution"]["new_screening"] is False
                    assert sample_size_eligible(row)
                    if d.n is None:
                        assert row["r3_wald_poolable"] and row["manual_poolable"]
                        assert row["Sample Size"] is None


    def test_vitamin_d_correction_leaves_quercetin_untouched(self):
        d, = tp.DECISIONS["MetaVir"]
        vitamin = _cached(d)
        quercetin = dict(vitamin, context_id="26047130|Quercetin|Prostate cancer")
        before = deepcopy(quercetin)
        tp._accept(tp._one([quercetin, vitamin], d), d, "test")
        assert quercetin == before
        with self.assertRaises(ValueError):
            tp._one([quercetin], d)


    def test_refuse_changed_evidence_or_competing_exclusions(self):
        for change in [
            {"Lower CI": None}, {"Effect Size": 1.43}, {"SE": 0}, {"Quality Score": "Fair"},
            {"cohort_latest_excluded": True}, {"disease_scope_pooling_selected": False},
            {"requires_key_review": True}, {"disease_hierarchy_parent_context_excluded": True},
        ]:
            with self.subTest(change=change):
                d = tp.DECISIONS["metaPee"][0]
                with self.assertRaises(ValueError):
                    tp._accept({**_cached(d), **change}, d, "test")


    def test_only_harmonized_overall_dii_estimate_is_selected(self):
        rows = []
        for eid, (sex, n, cases, point, lo, hi) in tp.ANTI_GROUPS.items():
            overall = eid == tp.ANTI_OVERALL
            rows.append({
                "Effect ID": eid, "context_id": tp.ANTI_CONTEXT, "Gender": sex,
                "Sample Size": n, "Cases": cases, "Effect Type": "OR",
                "Original Effect Size": point, "Original Lower CI": lo, "Original Upper CI": hi,
                "Effect Size": 1 / point if overall else point, "Lower CI": 1 / hi if overall else lo,
                "Upper CI": 1 / lo if overall else hi, "effect_inverted": overall, "policy_poolable": True,
                "Primary Estimate": True, "subexposure_pooling_selected": sex == "Female",
                "disease_hierarchy_pooling_selected": sex == "Female",
            })
        before = deepcopy(rows)
        tp._anti_selection(rows, "test")
        assert len(rows) == 3
        for key in ("Primary Estimate", "subexposure_pooling_selected", "disease_hierarchy_pooling_selected"):
            assert [r["Effect ID"] for r in rows if r[key]] == [tp.ANTI_OVERALL]
        for current, original in zip(rows, before):
            for key in ("Effect Size", "Lower CI", "Upper CI", "Original Effect Size", "Sample Size", "Cases"):
                assert current[key] == original[key]
        before[0]["Effect Size"] = 1.97
        with self.assertRaises(ValueError):
            tp._anti_selection(before, "test")

    def test_count_prefers_engine_result_or_final_scope_membership(self):
        selected = {"subexposure_pooling_selected": True}
        older = {"subexposure_projection": {"pooling_rows": 3}, "studies": [selected]}
        self.assertEqual(tp._count(older), 1)
        self.assertEqual(tp._count({**older, "studies": []}), 0)
        older["studies"].extend([{**selected, "disease_scope_pooling_selected": False},
                                 {**selected, "disease_hierarchy_pooling_selected": False}])
        self.assertEqual(tp._count(older), 1)
        self.assertEqual(tp._count({**older, "pooled_study_count": 0}), 0)
        with self.assertRaises(ValueError):
            tp._count({**older, "pooled_study_count": 4})
